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


if __name__ == "__main__":
    unittest.main()
