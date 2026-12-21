#!/usr/bin/env python3
"""Unit tests for ToolGuard least-privilege policy enforcement."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parent.parent
POLICY_PATH = PYTHON_DIR.parent / "mcp-tool-policy.json"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

from tool_guard import ToolGuard, within_limits


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ToolGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.guard = ToolGuard.from_path(POLICY_PATH, clock=self.clock)
        self.approved = ToolGuard.from_path(
            POLICY_PATH, approved={"run_sql"}, clock=self.clock
        )

    def test_rejects_allow_by_default_policy(self) -> None:
        bad_policy = {
            "server": "unsafe",
            "default_decision": "allow",
            "tools": {"read_file": {"risk": "read", "allowed_args": ["path"]}},
        }
        with self.assertRaises(ValueError):
            ToolGuard(bad_policy)

    def test_rejects_empty_tools_policy(self) -> None:
        empty_policy = {
            "server": "empty",
            "default_decision": "deny",
            "tools": {},
        }
        with self.assertRaises(ValueError):
            ToolGuard(empty_policy)

    def test_denies_undeclared_tool(self) -> None:
        decision = self.guard.decide("format_disk", {})
        self.assertFalse(decision.allowed)
        self.assertIn("not in the policy", decision.reason)

    def test_allows_valid_read_file_call(self) -> None:
        decision = self.guard.decide(
            "read_file", {"path": "src/app.ts", "start": 1, "end": 120}
        )
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason, "ok")

    def test_exposes_skip_dirs_from_policy(self) -> None:
        """策略 skip_dirs 需要被 guard 提供给搜索/列目录工具做剪枝。"""
        self.assertEqual(
            self.guard.skip_dirs(),
            (".git", "node_modules", ".venv", "__pycache__", "dist"),
        )

    def test_exposes_structured_output_caps_from_policy(self) -> None:
        """策略里的 output_cap 必须可被 guard 提供给服务端实际消费。"""
        caps = self.guard.output_cap("read_file")
        self.assertEqual(
            caps,
            {"max_lines": 400, "max_line_bytes": 2000, "max_bytes": 65536},
        )
        self.assertEqual(
            self.guard.output_cap("run_sql"), {"max_chars": 120}
        )

    def test_denies_unexpected_argument(self) -> None:
        decision = self.guard.decide(
            "read_file", {"path": "src/app.ts", "encoding": "utf8"}
        )
        self.assertFalse(decision.allowed)
        self.assertIn("unexpected argument", decision.reason)

    def test_denies_parent_traversal_path(self) -> None:
        decision = self.guard.decide("read_file", {"path": "../secrets.env"})
        self.assertFalse(decision.allowed)
        self.assertIn("escapes the workspace", decision.reason)

    def test_denies_absolute_and_home_and_backslash_paths(self) -> None:
        for bad_path in ("/etc/passwd", "~/.ssh/id_ed25519", "a\\..\\b", ""):
            decision = self.guard.decide("read_file", {"path": bad_path})
            self.assertFalse(decision.allowed)
            self.assertIn("escapes the workspace", decision.reason)

    def test_allows_normalized_in_workspace_dotdot(self) -> None:
        decision = self.guard.decide("read_file", {"path": "src/sub/../app.ts"})
        self.assertTrue(decision.allowed)

    def test_enforces_numeric_arg_limits(self) -> None:
        too_high = self.guard.decide(
            "search_text", {"query": "TODO", "max_results": 500}
        )
        self.assertFalse(too_high.allowed)
        self.assertIn("outside", too_high.reason)

        valid = self.guard.decide(
            "search_text", {"query": "TODO", "max_results": 20}
        )
        self.assertTrue(valid.allowed)

    def test_rejects_boolean_for_integer_limit(self) -> None:
        self.assertFalse(within_limits(True, {"min": 1, "max": 50}))
        self.assertTrue(within_limits(10, {"min": 1, "max": 50}))

    def test_denies_write_tool_without_approval(self) -> None:
        decision = self.guard.decide("run_sql", {"sql": "SELECT 1"})
        self.assertFalse(decision.allowed)
        self.assertIn("needs human approval", decision.reason)

    def test_allows_write_tool_with_approval_and_enforces_rate_limit(self) -> None:
        for idx in range(5):
            decision = self.approved.decide("run_sql", {"sql": f"SELECT {idx}"})
            self.assertTrue(decision.allowed)

        throttled = self.approved.decide("run_sql", {"sql": "SELECT 6"})
        self.assertFalse(throttled.allowed)
        self.assertIn("rate limit exceeded", throttled.reason)

        self.clock.advance(61.0)
        recovered = self.approved.decide("run_sql", {"sql": "SELECT 7"})
        self.assertTrue(recovered.allowed)


class AdversarialGuardTests(unittest.TestCase):
    """Edge cases raised while proving Linux/macOS parity in a clean-room container."""

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.guard = ToolGuard.from_path(POLICY_PATH, clock=self.clock)

    def test_rejects_control_characters_inside_a_segment(self) -> None:
        # A trailing newline used to slip through: Python's `$` also matches right before a
        # final "\n", so "hello.txt\n" satisfied ^[...]+$ (the TypeScript guard never did).
        for bad_path in (
            "hello.txt\n",
            "src/hello.txt\n",
            "src\n/hello.txt",
            "src/he\nllo.txt",
            "src/hello.txt\r",
            "src/\thello.txt",
        ):
            decision = self.guard.decide("read_file", {"path": bad_path})
            self.assertFalse(decision.allowed, repr(bad_path))
            self.assertIn("escapes the workspace", decision.reason)

    def test_traversal_variants_are_denied(self) -> None:
        for bad_path in (
            "..",
            "../",
            "../x",
            "a/../../x",
            "a/b/../../../x",
            "./../x",
            "a/./.././../x",
            "/",
            "//x",
            "src//../..",
            "~user",
            "src/~x",
            "src\\..\\x",
            "src/\x00",
        ):
            decision = self.guard.decide("read_file", {"path": bad_path})
            self.assertFalse(decision.allowed, repr(bad_path))
            self.assertIn("escapes the workspace", decision.reason)

    def test_in_workspace_normalization_is_still_allowed(self) -> None:
        for ok_path in (
            "src/sub/../app.ts",
            "./src/app.ts",
            "src/./app.ts",
            "a/b/../c/./d.txt",
            "dir with space/file name.txt",
            "src/",
        ):
            decision = self.guard.decide("read_file", {"path": ok_path})
            self.assertTrue(decision.allowed, repr(ok_path))

    def test_oversized_range_and_count_arguments_are_denied(self) -> None:
        cases = [
            ("read_file", {"path": "a.txt", "end": 401}),
            ("read_file", {"path": "a.txt", "end": 10**9}),
            ("read_file", {"path": "a.txt", "start": 0}),
            ("read_file", {"path": "a.txt", "start": 100001}),
            ("read_file", {"path": "a.txt", "end": 1.5}),
            ("read_file", {"path": "a.txt", "end": True}),
            ("search_text", {"query": "x", "max_results": 51}),
            ("search_text", {"query": "x", "max_results": 0}),
        ]
        for tool, args in cases:
            decision = self.guard.decide(tool, args)
            self.assertFalse(decision.allowed, f"{tool} {args}")
            self.assertIn("outside", decision.reason)

    def test_rate_limit_burst_admits_exactly_the_budget_then_recovers(self) -> None:
        approved = ToolGuard.from_path(
            POLICY_PATH, approved={"run_sql"}, clock=self.clock
        )
        burst = [
            approved.decide("run_sql", {"sql": f"SELECT {i}"}).allowed
            for i in range(50)
        ]
        self.assertEqual(burst, [True] * 5 + [False] * 45)
        self.clock.advance(61.0)
        again = [
            approved.decide("run_sql", {"sql": "SELECT x"}).allowed
            for _ in range(7)
        ]
        self.assertEqual(again, [True] * 5 + [False] * 2)

    def test_rejected_calls_do_not_consume_rate_limit_slots(self) -> None:
        approved = ToolGuard.from_path(
            POLICY_PATH, approved={"run_sql"}, clock=self.clock
        )
        for _ in range(100):
            rejected = approved.decide("run_sql", {"sql": "SELECT 1", "extra": 1})
            self.assertFalse(rejected.allowed)
        sixth = [
            approved.decide("run_sql", {"sql": "SELECT 1"}).allowed
            for _ in range(6)
        ]
        self.assertEqual(sixth, [True] * 5 + [False])

    def test_write_tool_approval_is_exact(self) -> None:
        wrong = ToolGuard.from_path(
            POLICY_PATH, approved={"list_files", "RUN_SQL", "run_sql "}
        )
        for args in (
            {"sql": "DROP TABLE orders"},
            {"sql": ""},
            {"sql": "SELECT 1", "path": "a"},
            {"path": "a"},
            {},
        ):
            decision = wrong.decide("run_sql", args)
            self.assertFalse(decision.allowed, str(args))
        refused = wrong.decide("run_sql", {"sql": "SELECT 1"})
        self.assertIn("needs human approval", refused.reason)
        right = ToolGuard.from_path(POLICY_PATH, approved={"run_sql"})
        self.assertTrue(right.decide("run_sql", {"sql": "SELECT 1"}).allowed)


if __name__ == "__main__":
    unittest.main()
