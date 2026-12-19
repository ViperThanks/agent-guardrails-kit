#!/usr/bin/env python3
"""Unit tests verifying anti_fake_test.py catches every fake-test pattern."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent.parent
FIXTURES = GATE_DIR / "fixtures"
if str(GATE_DIR) not in sys.path:
    sys.path.insert(0, str(GATE_DIR))

import anti_fake_test


class AntiFakeTestSuite(unittest.TestCase):
    def test_accepts_good_ts_and_py_tests(self) -> None:
        self.assertEqual(anti_fake_test.scan(FIXTURES / "good.test.ts"), [])
        self.assertEqual(anti_fake_test.scan(FIXTURES / "good_test.py"), [])

    def test_catches_tautologies(self) -> None:
        findings = anti_fake_test.scan(FIXTURES / "tautology.test.ts")
        self.assertGreaterEqual(len(findings), 3)
        self.assertTrue(all(f.startswith("tautology") for f in findings))

    def test_catches_skipped_and_focused(self) -> None:
        findings = anti_fake_test.scan(FIXTURES / "skipped.test.ts")
        rules = {f.split()[0] for f in findings}
        self.assertIn("skipped", rules)
        self.assertIn("focused", rules)
        self.assertIn("tautology", rules)

    def test_catches_missing_assertions(self) -> None:
        findings = anti_fake_test.scan(FIXTURES / "no_assert.test.ts")
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0].startswith("no-assert:"))

    def test_catches_swallowed_exceptions_in_ts_and_py(self) -> None:
        ts_findings = anti_fake_test.scan(FIXTURES / "swallowed.test.ts")
        self.assertTrue(any(f.startswith("swallowed") for f in ts_findings))

        py_findings = anti_fake_test.scan(FIXTURES / "swallowed_test.py")
        py_rules = {f.split()[0].rstrip(":") for f in py_findings}
        self.assertIn("swallowed", py_rules)
        self.assertIn("skipped", py_rules)
        self.assertIn("no-assert", py_rules)

    def test_catches_mocked_away_assertions_in_ts_and_py(self) -> None:
        ts_findings = anti_fake_test.scan(FIXTURES / "mocked_away.test.ts")
        self.assertTrue(any(f.startswith("mocked-away") for f in ts_findings))

        py_findings = anti_fake_test.scan(FIXTURES / "mocked_away_test.py")
        self.assertTrue(any(f.startswith("mocked-away") for f in py_findings))


if __name__ == "__main__":
    unittest.main()
