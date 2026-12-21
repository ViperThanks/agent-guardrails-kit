#!/usr/bin/env python3
"""Unit tests for policy-drift validators (positive pass and negative catch)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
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

    def test_structured_output_caps_reject_non_object_and_unknown_keys(self) -> None:
        """策略校验必须要求 output_cap 为结构化对象且字段齐全、值为正整数。"""
        policy_path = REPO_ROOT / "mcp-servers" / "mcp-tool-policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        self.assertEqual(
            policy["tools"]["read_file"]["output_cap"],
            {"max_lines": 400, "max_line_bytes": 2000, "max_bytes": 65536},
        )
        broken = json.loads(json.dumps(policy))
        broken["tools"]["list_files"]["output_cap"] = "200 entries"
        joined = "\n".join(policy_check.check_policy(broken))
        self.assertIn("output_cap must be an object", joined)

        missing_key = json.loads(json.dumps(policy))
        del missing_key["tools"]["search_text"]["output_cap"]["max_line_bytes"]
        joined = "\n".join(policy_check.check_policy(missing_key))
        self.assertIn("output_cap missing key(s): max_line_bytes", joined)
        self.assertIn("output_cap.max_lines must be a positive integer", "\n".join(
            policy_check.check_policy(
                {
                    **json.loads(json.dumps(policy)),
                    "tools": {
                        **policy["tools"],
                        "read_file": {
                            **policy["tools"]["read_file"],
                            "output_cap": {
                                "max_lines": 0,
                                "max_line_bytes": 2000,
                                "max_bytes": 65536,
                            },
                        },
                    },
                }
            )
        ))

    def test_output_cap_drift_from_source_constants_is_rejected(self) -> None:
        """策略 output_cap 与 Python/TS 源码常量任一不一致都必须报漂移。"""
        policy_path = REPO_ROOT / "mcp-servers" / "mcp-tool-policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy["tools"]["read_file"]["output_cap"]["max_lines"] = 999
        sources = [
            REPO_ROOT / "mcp-servers" / "python" / "server.py",
            REPO_ROOT / "mcp-servers" / "typescript" / "server.ts",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            drifted = Path(tmp) / "policy.json"
            drifted.write_text(json.dumps(policy), encoding="utf-8")
            joined = "\n".join(policy_check.validate(drifted, sources))
        self.assertIn(
            "read_file output_cap.max_lines=999 but source constant MAX_READ_LINES=400",
            joined,
        )
        self.assertIn(
            "read_file output_cap.max_lines=999 but source constant MAX_LINES=400",
            joined,
        )

    def test_policy_registers_skip_dirs_and_rejects_invalid_values(self) -> None:
        """策略必须登记 skip_dirs 剪枝目录，policy_check 校验其结构与默认条目。"""
        policy_path = REPO_ROOT / "mcp-servers" / "mcp-tool-policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        self.assertEqual(
            policy["skip_dirs"],
            [".git", "node_modules", ".venv", "__pycache__", "dist"],
        )
        missing_field = json.loads(json.dumps(policy))
        del missing_field["skip_dirs"]
        self.assertIn(
            "skip_dirs must be a list of non-empty directory names",
            "\n".join(policy_check.check_policy(missing_field)),
        )
        missing_entry = json.loads(json.dumps(policy))
        missing_entry["skip_dirs"] = [".git", ".venv", "__pycache__", "dist"]
        self.assertIn(
            "skip_dirs missing required entries: node_modules",
            "\n".join(policy_check.check_policy(missing_entry)),
        )
        unknown_key = json.loads(json.dumps(policy))
        unknown_key["skip_dir"] = [".git"]
        self.assertIn(
            "unknown top-level policy key: skip_dir",
            "\n".join(policy_check.check_policy(unknown_key)),
        )

    def test_gwt_requires_whole_words_and_missing_ac_is_caught(self) -> None:
        """GWT 判定必须整词匹配，避免 whenever/strengthen 子串绕过负例。"""
        self.assertFalse(
            verify_spec.gwt_ok(
                "Given the CSV source, whenever export runs, strengthen the columns"
            )
        )
        self.assertTrue(
            verify_spec.gwt_ok("Given the CSV, when export runs, then columns appear")
        )
        fixture = GATE_DIR / "fixtures" / "ac_without_gwt.spec.md"
        self.assertEqual(
            verify_spec.verify(fixture),
            ["R1 has no Given/When/Then acceptance criterion"],
        )

    def test_gate_clis_fail_closed_on_missing_paths(self) -> None:
        """lint_rules / context_budget / verify_spec / policy_check 对不存在路径必须 rc=2。"""
        lint_missing = subprocess.run(
            [
                sys.executable,
                str(GATE_DIR / "lint_rules.py"),
                str(REPO_ROOT / "examples" / "AGENTS.md"),
                "does-not-exist-dir",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(lint_missing.returncode, 2)
        self.assertIn("[FAIL] path not found", lint_missing.stdout)

        budget_missing = subprocess.run(
            [
                sys.executable,
                str(GATE_DIR / "context_budget.py"),
                "does-not-exist-dir",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(budget_missing.returncode, 2)
        self.assertIn("[FAIL] path not found", budget_missing.stdout)

        spec_missing = subprocess.run(
            [
                sys.executable,
                str(GATE_DIR / "verify_spec.py"),
                "does-not-exist.spec.md",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(spec_missing.returncode, 2)
        self.assertIn("[FAIL] path not found", spec_missing.stdout)

        policy_missing = subprocess.run(
            [
                sys.executable,
                str(GATE_DIR / "policy_check.py"),
                "--policy",
                "does-not-exist-policy.json",
                str(REPO_ROOT / "mcp-servers" / "python" / "server.py"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(policy_missing.returncode, 2)
        self.assertIn("[FAIL] path not found", policy_missing.stdout)

    def test_context_budget_oversized_text_fails_instead_of_silent_drop(self) -> None:
        """超过 2 MB 的文本文件必须显式 FAIL 并出现在输出里，不能静默计为 0。"""
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "big.md"
            big.write_bytes(b"a" * (context_budget.MAX_FILE_BYTES + 64))
            result = subprocess.run(
                [
                    sys.executable,
                    str(GATE_DIR / "context_budget.py"),
                    tmp,
                    "--budget",
                    str(10_000_000),
                    "--per-file",
                    str(10_000_000),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("over the 2,000,000-byte inspection cap", result.stdout)
        self.assertIn("big.md", result.stdout)
        self.assertIn("scanned 1 files", result.stdout)

    def test_context_budget_reports_binary_and_fail_on_skipped(self) -> None:
        """二进制文件必须计数打印；--fail-on-skipped 时跳过文件即判失败。"""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "ok.md").write_text("hello\n", encoding="utf-8")
            (Path(tmp) / "blob.bin").write_bytes(b"abc\x00def")
            base_cmd = [
                sys.executable,
                str(GATE_DIR / "context_budget.py"),
                tmp,
                "--budget",
                "10000",
                "--per-file",
                "2000",
            ]
            ok = subprocess.run(
                base_cmd, capture_output=True, text=True, check=False
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("scanned 2 files", ok.stdout)
            self.assertIn("skipped 1 binary files", ok.stdout)

            strict = subprocess.run(
                [*base_cmd, "--fail-on-skipped"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)
            self.assertIn("[FAIL] skipped 1 file(s)", strict.stdout)

    def test_context_budget_empty_input_requires_allow_empty(self) -> None:
        """空目录默认 fail-closed，--allow-empty 才能放行零文件扫描。"""
        with tempfile.TemporaryDirectory() as tmp:
            denied = subprocess.run(
                [sys.executable, str(GATE_DIR / "context_budget.py"), tmp],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(denied.returncode, 2)
            self.assertIn("no files matched", denied.stdout)
            allowed = subprocess.run(
                [
                    sys.executable,
                    str(GATE_DIR / "context_budget.py"),
                    tmp,
                    "--allow-empty",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
            self.assertIn("scanned 0 files", allowed.stdout)


if __name__ == "__main__":
    unittest.main()
