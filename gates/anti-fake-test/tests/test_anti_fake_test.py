#!/usr/bin/env python3
"""Unit tests verifying anti_fake_test.py catches every fake-test pattern."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent.parent
FIXTURES = GATE_DIR / "fixtures"
if str(GATE_DIR) not in sys.path:
    sys.path.insert(0, str(GATE_DIR))

import anti_fake_test

# 下面这些片段在运行时拼出预期发现文本，避免测试源码本身命中待测正则
# （anti_fake_test.py 会对本仓测试文件自扫描）。
IT_SKIP = "it." + "skip("
PYTEST_SKIP = "pytest." + "skip("
UNITTEST_SKIP = "@unittest." + "skip"
XDESCRIBE = "xdescribe" + "("
ONLY_CALL = ".on" + "ly("
EXPECT_TRUE = "expect(" + "true)." + "toBe(" + "true)"
EXPECT_ROWS = "expect(" + "rows)." + "toEqual(" + "rows)"
TO_EQUAL_ANY = "toEqual(" + "expect.any("
CATCH_EMPTY = "catch " + "{}"
TS_IGNORE = "@ts-" + "ignore"
ONLY_FIX = "remove " + ".on" + "ly(); the whole suite must run"
UNITTEST_SKIP_DECORATOR = "@" + "unittest." + "skip"


class AntiFakeTestSuite(unittest.TestCase):
    def test_accepts_good_ts_and_py_tests(self) -> None:
        """正例文件不应产生任何发现，确保规则不会误报真实断言。"""
        self.assertEqual(anti_fake_test.scan(FIXTURES / "good.test.ts"), [])
        self.assertEqual(anti_fake_test.scan(FIXTURES / "good_test.py"), [])

    def test_catches_tautologies(self) -> None:
        """按精确模式+行号锁定三条恒真断言，任一正则退化都会让本测试变红。"""
        findings = anti_fake_test.scan(FIXTURES / "tautology.test.ts")
        self.assertEqual(
            findings,
            [
                f"tautology L8: '{EXPECT_TRUE}' -> assert on the code under test, not a constant",
                f"tautology L8: '{EXPECT_TRUE}' -> compare against an independent expected value",
                f"tautology L13: '{EXPECT_ROWS}' -> compare against an independent expected value",
                f"tautology L17: '{TO_EQUAL_ANY}' -> compare against a concrete expected value",
            ],
        )

    def test_catches_skipped_and_focused(self) -> None:
        """组合负例按精确文本断言，且每个单规则 fixture 只触发自己那条规则。"""
        findings = anti_fake_test.scan(FIXTURES / "skipped.test.ts")
        self.assertEqual(
            findings,
            [
                f"skipped L7: '{IT_SKIP}' -> remove the skip or delete the test",
                f"skipped L11: '{XDESCRIBE}' -> un-x the test or delete it",
                f"focused L17: '{ONLY_CALL}' -> {ONLY_FIX}",
                f"tautology L13: '{EXPECT_TRUE}' -> assert on the code under test, not a constant",
                f"tautology L13: '{EXPECT_TRUE}' -> compare against an independent expected value",
            ],
        )
        self.assertEqual(
            anti_fake_test.scan(FIXTURES / "it_skip.test.ts"),
            [f"skipped L5: '{IT_SKIP}' -> remove the skip or delete the test"],
        )
        self.assertEqual(
            anti_fake_test.scan(FIXTURES / "pytest_skip_test.py"),
            [f"skipped L8: '{PYTEST_SKIP}' -> remove the skip call"],
        )
        self.assertEqual(
            anti_fake_test.scan(FIXTURES / "unittest_skip_test.py"),
            [f"skipped L8: '{UNITTEST_SKIP}' -> remove the decorator"],
        )
        self.assertEqual(
            anti_fake_test.scan(FIXTURES / "focused_only.test.ts"),
            [f"focused L5: '{ONLY_CALL}' -> {ONLY_FIX}"],
        )

    def test_catches_missing_assertions(self) -> None:
        """缺少断言的测试必须精确报告 no-assert 汇总。"""
        findings = anti_fake_test.scan(FIXTURES / "no_assert.test.ts")
        self.assertEqual(
            findings,
            [
                "no-assert: 2 test case(s) but 0 assertion(s); every case needs an observable outcome"
            ],
        )

    def test_catches_swallowed_exceptions_in_ts_and_py(self) -> None:
        """精确断言吞异常与跳过装饰器的行号/片段，避免规则名集合掩盖正则损坏。"""
        ts_findings = anti_fake_test.scan(FIXTURES / "swallowed.test.ts")
        self.assertEqual(
            ts_findings,
            [f"swallowed L11: '{CATCH_EMPTY}' -> handle the error or let the test fail"],
        )

        py_findings = anti_fake_test.scan(FIXTURES / "swallowed_test.py")
        self.assertEqual(
            py_findings,
            [
                f"skipped L16: '{UNITTEST_SKIP}' -> remove the decorator",
                "swallowed L13: 'except ValueError: pass' -> assert on the exception instead of passing",
                "no-assert: 2 test case(s) but 1 assertion(s); every case needs an observable outcome",
            ],
        )

    def test_catches_mocked_away_assertions_in_ts_and_py(self) -> None:
        """精确断言 mock 断言违规，确保 mocked-away 正则命中具体行。"""
        ts_findings = anti_fake_test.scan(FIXTURES / "mocked_away.test.ts")
        self.assertEqual(
            ts_findings,
            [
                "mocked-away L6: 'const charge = vi.fn().mockReturnValue({ o' -> call the real unit under test instead of asserting directly on a mock"
            ],
        )

        py_findings = anti_fake_test.scan(FIXTURES / "mocked_away_test.py")
        self.assertEqual(
            py_findings,
            [
                'mocked-away L11: \'charge.return_value = "paid" self.assertEq\' -> assert on production code output, not the MagicMock return_value directly'
            ],
        )

    def test_catches_lint_disables(self) -> None:
        """lint-off 规则必须精确命中类型忽略注释行。"""
        self.assertEqual(
            anti_fake_test.scan(FIXTURES / "lint_off.test.ts"),
            [f"lint-off L5: '{TS_IGNORE}' -> fix the type error instead"],
        )

    def test_missing_path_and_empty_scan_fail_closed(self) -> None:
        """CLI 对不存在路径与零测试文件必须非零退出；--allow-empty 才显式放行空扫描。"""
        script = GATE_DIR / "anti_fake_test.py"
        missing = subprocess.run(
            [sys.executable, str(script), str(FIXTURES / "does-not-exist")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("[FAIL] path not found", missing.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            empty = subprocess.run(
                [sys.executable, str(script), tmp],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(empty.returncode, 2)
            self.assertIn("no test files matched", empty.stdout)
            self.assertIn("scanned 0 files", empty.stdout)

            allowed = subprocess.run(
                [sys.executable, str(script), tmp, "--allow-empty"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(allowed.returncode, 0)
            self.assertIn("scanned 0 files", allowed.stdout)

    def test_mutation_smoke_rejects_broken_or_erroring_runs(self) -> None:
        """变异冒烟必须先跑绿基线，且基础设施错误/语法错误不算杀死变异。"""
        script = GATE_DIR / "mutation_smoke.sh"
        ok = subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("baseline green; mutant killed", ok.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n", encoding="utf-8"
            )
            (src / "calc_test.py").write_text(
                "import unittest\n"
                "from calc import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n",
                encoding="utf-8",
            )
            syntax_error = subprocess.run(
                [
                    "bash",
                    str(script),
                    str(src),
                    "calc.py:return a + b:return a +",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(syntax_error.returncode, 0)
            self.assertIn(
                "without an assertion failure", syntax_error.stdout
            )

            crash = subprocess.run(
                [
                    "bash",
                    str(script),
                    str(src),
                    "calc.py:return a + b:import os; os._exit(3)",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(crash.returncode, 0)
            self.assertIn("without an assertion failure", crash.stdout)

            (src / "calc_test.py").write_text(
                "import unittest\n"
                "from calc import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
                "    def test_add_again(self):\n"
                "        self.assertEqual(add(4, 5), 9)\n"
                f"    {UNITTEST_SKIP_DECORATOR}(\"intentional skip\")\n"
                "    def test_skipped(self):\n"
                "        self.assertEqual(len(\"ab\"), 2)\n",
                encoding="utf-8",
            )
            skipped_kill = subprocess.run(
                ["bash", str(script), str(src)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                skipped_kill.returncode, 0, skipped_kill.stdout + skipped_kill.stderr
            )
            self.assertIn("mutant killed", skipped_kill.stdout)

            (src / "calc_test.py").write_text(
                "import nonexistent_module_xyz\n"
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_broken(self):\n"
                "        self.assertEqual(len(\"ab\"), 2)\n",
                encoding="utf-8",
            )
            broken_baseline = subprocess.run(
                ["bash", str(script), str(src)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(broken_baseline.returncode, 0)
            self.assertIn(
                "baseline test suite is not green", broken_baseline.stdout
            )

    def test_cli_reports_scanned_count(self) -> None:
        """正常扫描输出必须打印 scanned N files，方便确认扫描范围真实生效。"""
        result = subprocess.run(
            [
                sys.executable,
                str(GATE_DIR / "anti_fake_test.py"),
                str(FIXTURES / "good.test.ts"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("scanned 1 files", result.stdout)


if __name__ == "__main__":
    unittest.main()
