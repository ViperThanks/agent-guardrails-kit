#!/usr/bin/env python3
"""Static verification gate that detects tests that cannot meaningfully fail.

Usage:
  python3 anti_fake_test.py PATH [PATH ...]

Scans *.test.ts, *.spec.ts, *.test.js, *.spec.js, *.test.tsx, *.spec.tsx,
test_*.py, and *_test.py. Every finding names the rule, line number, and fix:
  skipped      it.skip / test.skip / describe.skip / xit / xdescribe,
               @pytest.mark.skip / pytest.skip / @unittest.skip
  focused      .only(): one passing test is not a passing suite
  tautology    expect(true).toBe(true), expect(x).toEqual(x), assert True,
               assert x == x, assertEqual(x, x), toEqual(expect.any(...))
  mocked-away  asserting directly on a mock/stub's own configured return value
               instead of calling production code
  no-assert    more test cases than assertions
  swallowed    empty catch block, "except ...: pass", bare "except:"
  snapshot     snapshot assertions with zero explicit outcome assertions
  lint-off     eslint-disable, @ts-ignore, @ts-expect-error, # noqa,
               # type: ignore inside a test file

Exit 1 when any scanned file trips a rule.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TS_SUFFIXES = (
    ".test.ts",
    ".spec.ts",
    ".test.js",
    ".spec.js",
    ".test.tsx",
    ".spec.tsx",
)
SKIP_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    "dist",
    "build",
}

PATTERN_RULES: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "skipped",
        [
            (
                r"\b(?:it|test|describe)\.(?:skip|todo)\s*\(",
                "remove the skip or delete the test",
            ),
            (r"\bx(?:it|describe)\s*\(", "un-x the test or delete it"),
            (r"@pytest\.mark\.skip", "remove the marker or delete the test"),
            (r"pytest\.skip\(", "remove the skip call"),
            (r"@unittest\.skip", "remove the decorator"),
        ],
    ),
    (
        "focused",
        [
            (r"\.(?:only)\s*\(", "remove .only(); the whole suite must run"),
        ],
    ),
    (
        "tautology",
        [
            (
                r"expect\(\s*(true|false|\d+)\s*\)\s*\.to(?:Be|Equal|StrictEqual)\(\s*\1\s*\)",
                "assert on the code under test, not a constant",
            ),
            (
                r"expect\(\s*true\s*\)\s*\.toBeTruthy\(\s*\)",
                "assert on the code under test, not true",
            ),
            (
                r"expect\(\s*(\w+)\s*\)\s*\.to(?:Be|Equal|StrictEqual)\(\s*\1\s*\)",
                "compare against an independent expected value",
            ),
            (r"\bassert\s+True\b", "assert on the code under test"),
            (
                r"\bassert\s+(\w+)\s*==\s*\1\b",
                "compare against an independent expected value",
            ),
            (
                r"assertEqual\(\s*(\w+)\s*,\s*\1\s*\)",
                "compare against an independent expected value",
            ),
            (
                r"toEqual\(\s*expect\.any\(",
                "compare against a concrete expected value",
            ),
        ],
    ),
    (
        "mocked-away",
        [
            (
                r"const\s+(\w+)\s*=\s*(?:vi|jest)\.fn\([^)]*\)(?:\.mockReturnValue\([^)]*\))?[\s\S]{0,160}?expect\(\s*\1\s*\(",
                "call the real unit under test instead of asserting directly on a mock",
            ),
            (
                r"(\w+)\.mockReturnValue\([^)]*\)[\s\S]{0,160}?expect\(\s*\1\s*\(",
                "assert on production code that uses the collaborator, not the mock itself",
            ),
            (
                r"(\w+)\.return_value\s*=[^\n]+[\s\S]{0,160}?(?:assert\s+\1\s*\(|assertEqual\(\s*\1\s*\()",
                "assert on production code output, not the MagicMock return_value directly",
            ),
        ],
    ),
    (
        "swallowed",
        [
            (
                r"catch\s*(\(\s*\w*\s*\))?\s*\{\s*\}",
                "handle the error or let the test fail",
            ),
            (
                r"except[^:\n]*:\s*\n\s*pass\b",
                "assert on the exception instead of passing",
            ),
            (r"except\s*:", "catch a specific exception type"),
        ],
    ),
    (
        "lint-off",
        [
            (
                r"eslint-disable",
                "fix the lint error; disables hide defects",
            ),
            (r"@ts-(?:ignore|expect-error)", "fix the type error instead"),
            (r"#\s*noqa", "fix the lint error instead of silencing it"),
            (r"#\s*type:\s*ignore", "fix the type error instead"),
        ],
    ),
]

TS_CASE = re.compile(r"^\s*(?:it|test)\s*\(", re.MULTILINE)
TS_ASSERT = re.compile(
    r"\bexpect\s*\(|\bassert\.\w+\s*\(|\bassert\s*\(|toThrow|rejects"
)
PY_CASE = re.compile(r"^\s*def test_\w+\s*\(", re.MULTILINE)
PY_ASSERT = re.compile(
    r"\bassert\b|self\.assert|assertRaises|pytest\.raises"
)
SNAPSHOT = re.compile(
    r"toMatchSnapshot|toMatchFileSnapshot|toMatchInlineSnapshot"
)
EXPLICIT = re.compile(
    r"toBe|toEqual|toThrow|toStrictEqual|toHaveBeenCalled|toContain\b"
    r"|toMatch\(|toRaise|assert\."
)


def is_test_file(path: Path) -> bool:
    name = path.name
    if name.endswith(TS_SUFFIXES):
        return True
    return name.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


def collect(paths: list[Path]) -> list[Path]:
    """收集路径下的测试文件；真实文件直接纳入，目录递归并跳过依赖/构建目录。"""
    files: list[Path] = []
    for root in paths:
        if root.is_file():
            files.append(root)
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if SKIP_DIRS.intersection(path.parts):
                continue
            if is_test_file(path):
                files.append(path)
    return files


def scan(path: Path) -> list[str]:
    """扫描单个测试文件，逐条返回带规则名/行号/命中片段的发现；空列表表示干净。"""
    text = path.read_text(encoding="utf-8")
    findings: list[str] = []
    for rule, patterns in PATTERN_RULES:
        for pattern, fix in patterns:
            for match in re.finditer(pattern, text):
                line = text.count("\n", 0, match.start()) + 1
                snippet = " ".join(match.group(0).split())[:42]
                findings.append(f"{rule} L{line}: '{snippet}' -> {fix}")

    is_ts = path.name.endswith(TS_SUFFIXES)
    cases = len((TS_CASE if is_ts else PY_CASE).findall(text))
    asserts = len((TS_ASSERT if is_ts else PY_ASSERT).findall(text))
    if cases and asserts < cases:
        findings.append(
            f"no-assert: {cases} test case(s) but {asserts} "
            f"assertion(s); every case needs an observable outcome"
        )
    if is_ts and SNAPSHOT.search(text) and not EXPLICIT.search(text):
        findings.append(
            "snapshot: snapshot calls only; add at least one "
            "explicit assertion (toEqual, toThrow, ...)"
        )
    return findings


def main() -> int:
    """入口：路径不存在或零测试文件默认 fail-closed（退出码 2），--allow-empty 可显式放行空扫描。"""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow scanning zero matched test files",
    )
    args = ap.parse_args()
    paths = [Path(p) for p in args.paths]
    missing = [path for path in paths if not path.exists()]
    if missing:
        for path in missing:
            print(f"[FAIL] path not found: {path}")
        print("scanned 0 files")
        print("fake-test scan: missing path")
        return 2
    files = collect(paths)
    if not files:
        print("scanned 0 files")
        if not args.allow_empty:
            print("[FAIL] no test files matched (pass --allow-empty to allow)")
            return 2
        print("fake-test scan: 0 clean, 0 flagged")
        return 0
    failed = 0
    for path in files:
        findings = scan(path)
        if findings:
            failed += 1
            for finding in findings:
                print(f"[FAIL] {path}: {finding}")
        else:
            print(f"[OK]   {path}")
    clean = len(files) - failed
    print(f"scanned {len(files)} files")
    print(f"fake-test scan: {clean} clean, {failed} flagged")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
