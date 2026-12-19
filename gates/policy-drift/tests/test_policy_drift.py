#!/usr/bin/env python3
"""Unit tests for policy-drift validators (positive pass and negative catch)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = GATE_DIR.parent.parent
if str(GATE_DIR) not in sys.path:
    sys.path.insert(0, str(GATE_DIR))

import context_budget
import lint_rules
import policy_check
import verify_spec


class PolicyDriftTests(unittest.TestCase):
    def test_mcp_policy_matches_python_and_ts_servers(self) -> None:
        policy = REPO_ROOT / "mcp-servers" / "mcp-tool-policy.json"
        sources = [
            REPO_ROOT / "mcp-servers" / "python" / "server.py",
            REPO_ROOT / "mcp-servers" / "typescript" / "server.ts",
        ]
        problems = policy_check.validate(policy, sources)
        self.assertEqual(problems, [])

    def test_bad_policy_is_rejected(self) -> None:
        bad_policy = json.loads(
            (GATE_DIR / "fixtures" / "bad-policy.json").read_text(
                encoding="utf-8"
            )
        )
        problems = policy_check.check_policy(bad_policy)
        joined = "\n".join(problems)
        self.assertIn("default_decision is not 'deny'", joined)
        self.assertIn("readOnlyHint contradicts risk", joined)
        self.assertIn("write tool lacks requires_approval", joined)
        self.assertIn("write tool lacks a rate limit", joined)
        self.assertIn("no output_cap", joined)

    def test_examples_rules_and_root_pass_lint(self) -> None:
        root_md = REPO_ROOT / "examples" / "AGENTS.md"
        self.assertEqual(lint_rules.lint_root_file(root_md, 150, 4096), [])
        rules_dir = REPO_ROOT / "examples" / "rules"
        rule_files = sorted(rules_dir.glob("*.md"))
        self.assertGreaterEqual(len(rule_files), 4)
        for rule_file in rule_files:
            self.assertEqual(lint_rules.lint_rule_file(rule_file), [])

    def test_bad_rule_fixture_trips_lint(self) -> None:
        problems = lint_rules.lint_rule_file(
            GATE_DIR / "fixtures" / "bad-rule.md"
        )
        joined = "\n".join(problems)
        self.assertIn("module rules must load: on-match", joined)
        self.assertIn("missing section '## Stop conditions'", joined)
        self.assertIn("without a 'Why:' line", joined)
        self.assertIn("vague phrase", joined)

    def test_good_and_bad_specs(self) -> None:
        good = REPO_ROOT / "examples" / "specs" / "0142-csv-export.spec.md"
        self.assertEqual(verify_spec.verify(good), [])

        bad = GATE_DIR / "fixtures" / "bad.spec.md"
        problems = verify_spec.verify(bad)
        joined = "\n".join(problems)
        self.assertIn("missing section '## Risks'", joined)
        self.assertIn("unresolved marker 'TBD'", joined)
        self.assertIn("no Given/When/Then acceptance criterion", joined)

    def test_context_budget_measures_examples_within_32kib(self) -> None:
        examples_dir = REPO_ROOT / "examples"
        files = context_budget.iter_files([examples_dir], [])
        self.assertGreater(len(files), 0)
        total_bytes = 0
        for f in files:
            measured = context_budget.measure(f)
            self.assertIsNotNone(measured)
            if measured is not None:
                total_bytes += measured[1]
        self.assertLess(total_bytes, 32_768)


if __name__ == "__main__":
    unittest.main()
