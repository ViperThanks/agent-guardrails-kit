#!/usr/bin/env python3
"""Single-command verification harness for agent-guardrails-kit.

Runs every check deterministically with zero skipped checks:
  1. Python syntax check (py_compile) across all repository .py files
  2. Python ToolGuard unit tests
  3. Python MCP server stdio JSON-RPC integration tests
  4. TypeScript strict typecheck (tsc --noEmit)
  5. TypeScript ToolGuard unit + MCP stdio JSON-RPC integration tests
  6. MCP policy-vs-source drift check (Python + TypeScript servers)
  7. Layered instruction & rule lint (AGENTS.md + rules/*.md + 32 KiB cap)
  8. Context & byte budget gate (examples/ and gates/)
  9. Spec readiness gate (examples/specs/0142-csv-export.spec.md)
 10. Policy-drift validator unit & negative-fixture suite
 11. Anti-fake-test self-scan across all real test files in this repo
 12. Anti-fake-test unit & negative-fixture suite
 13. Mutation smoke test (proves unit tests kill an injected defect)

Usage:
  python3 scripts/verify_all.py [--verbose]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class CheckResult:
    name: str
    passed: bool
    duration_s: float
    output: str


def find_mcp_python() -> str:
    """Return a Python interpreter that can import the `mcp` SDK."""
    venv_py = REPO_ROOT / "mcp-servers" / "python" / ".venv" / "bin" / "python"
    candidates = [str(venv_py)] if venv_py.exists() else []
    candidates.append(sys.executable)
    for exe in candidates:
        probe = subprocess.run(
            [exe, "-c", "import mcp"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            return exe
    return str(venv_py)


def py_compile_all() -> list[str]:
    py_files = sorted(
        str(p)
        for p in REPO_ROOT.rglob("*.py")
        if not {".venv", "node_modules", ".git", "__pycache__"}.intersection(
            p.parts
        )
    )
    return [sys.executable, "-m", "py_compile", *py_files]


def run_check(
    name: str, cmd: list[str], cwd: Path = REPO_ROOT
) -> CheckResult:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = (proc.stdout + proc.stderr).strip()
        passed = proc.returncode == 0
    except FileNotFoundError as exc:
        output = f"executable not found: {exc}"
        passed = False
    elapsed = time.monotonic() - start
    return CheckResult(name=name, passed=passed, duration_s=elapsed, output=output)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--verbose", action="store_true", help="print full output")
    args = ap.parse_args()

    py = sys.executable
    mcp_py = find_mcp_python()
    ts_dir = REPO_ROOT / "mcp-servers" / "typescript"

    checks: list[tuple[str, list[str], Path]] = [
        ("1. Python syntax (py_compile)", py_compile_all(), REPO_ROOT),
        (
            "2. Python ToolGuard unit tests",
            [
                py,
                "-m",
                "unittest",
                "discover",
                "-s",
                "mcp-servers/python/tests",
                "-p",
                "test_tool_guard.py",
                "-v",
            ],
            REPO_ROOT,
        ),
        (
            "3. Python MCP stdio roundtrip",
            [
                mcp_py,
                "-m",
                "unittest",
                "discover",
                "-s",
                "mcp-servers/python/tests",
                "-p",
                "test_mcp_stdio.py",
                "-v",
            ],
            REPO_ROOT,
        ),
        (
            "4. TypeScript strict typecheck",
            ["npm", "run", "typecheck"],
            ts_dir,
        ),
        (
            "5. TypeScript unit + MCP stdio roundtrip",
            ["npm", "test"],
            ts_dir,
        ),
        (
            "6. MCP policy-vs-source drift check",
            [
                py,
                "gates/policy-drift/policy_check.py",
                "--policy",
                "mcp-servers/mcp-tool-policy.json",
                "mcp-servers/python/server.py",
                "mcp-servers/typescript/server.ts",
            ],
            REPO_ROOT,
        ),
        (
            "7. Instruction & rules lint (32 KiB cap)",
            [
                py,
                "gates/policy-drift/lint_rules.py",
                "examples/AGENTS.md",
                "examples/rules",
            ],
            REPO_ROOT,
        ),
        (
            "8. Context & byte budget gate",
            [
                py,
                "gates/policy-drift/context_budget.py",
                "examples",
                "--budget",
                "10000",
                "--per-file",
                "2000",
                "--max-bytes",
                "32768",
            ],
            REPO_ROOT,
        ),
        (
            "9. Spec readiness gate",
            [
                py,
                "gates/policy-drift/verify_spec.py",
                "examples/specs/0142-csv-export.spec.md",
            ],
            REPO_ROOT,
        ),
        (
            "10. Policy-drift unit & negative tests",
            [
                py,
                "-m",
                "unittest",
                "discover",
                "-s",
                "gates/policy-drift/tests",
                "-p",
                "test_*.py",
                "-v",
            ],
            REPO_ROOT,
        ),
        (
            "11. Anti-fake-test self-scan (repo tests)",
            [
                py,
                "gates/anti-fake-test/anti_fake_test.py",
                "mcp-servers/python/tests",
                "mcp-servers/typescript/tests",
                "gates/policy-drift/tests",
                "gates/anti-fake-test/tests",
                "gates/anti-fake-test/fixtures/good.test.ts",
                "gates/anti-fake-test/fixtures/good_test.py",
                "gates/anti-fake-test/fixtures/calc/calc_test.py",
            ],
            REPO_ROOT,
        ),
        (
            "12. Anti-fake-test unit & negative tests",
            [
                py,
                "-m",
                "unittest",
                "discover",
                "-s",
                "gates/anti-fake-test/tests",
                "-p",
                "test_*.py",
                "-v",
            ],
            REPO_ROOT,
        ),
        (
            "13. Mutation smoke gate",
            [
                "bash",
                "-c",
                # 除 fixture 外，再对本仓 ToolGuard 与 anti-fake-test 套件注入 3 处变异，
                # 基线必须先绿、且只有断言失败才算杀死变异。
                " && ".join(
                    [
                        "bash gates/anti-fake-test/mutation_smoke.sh",
                        "bash gates/anti-fake-test/mutation_smoke.sh "
                        "mcp-servers 'python/tool_guard.py:segment == \"..\":segment == \".__\"' "
                        "'python3 -m unittest discover -s python/tests -p test_tool_guard.py'",
                        "bash gates/anti-fake-test/mutation_smoke.sh "
                        "mcp-servers 'python/tool_guard.py:len(window) >= limit:len(window) > limit' "
                        "'python3 -m unittest discover -s python/tests -p test_tool_guard.py'",
                        "bash gates/anti-fake-test/mutation_smoke.sh "
                        "gates/anti-fake-test 'anti_fake_test.py:pytest\\.skip\\(:pytest\\.skipx\\(' "
                        "'python3 -m unittest discover -s tests -p test_anti_fake_test.py'",
                    ]
                ),
            ],
            REPO_ROOT,
        ),
    ]

    results: list[CheckResult] = []
    print("agent-guardrails-kit verification suite")
    print("=" * 68)
    for name, cmd, cwd in checks:
        res = run_check(name, cmd, cwd=cwd)
        results.append(res)
        status = "PASS" if res.passed else "FAIL"
        print(f"[{status}] {res.name:<44s} ({res.duration_s:.2f}s)")
        if args.verbose or not res.passed:
            for line in res.output.splitlines():
                print(f"       {line}")

    passed_count = sum(1 for r in results if r.passed)
    failed_count = len(results) - passed_count
    print("=" * 68)
    print(
        f"Summary: {passed_count}/{len(results)} checks passed, "
        f"{failed_count} failed, 0 skipped"
    )
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
