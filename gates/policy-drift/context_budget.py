#!/usr/bin/env python3
"""Measure token and byte budgets for instruction and repository slices.

Usage:
  python3 context_budget.py PATH [PATH ...] [--budget N] [--per-file N]
      [--max-bytes N] [--top K] [--exclude GLOB]

Tokens are estimated conservatively as ceil(characters / 4). Exits 1 when
total tokens exceed --budget, total UTF-8 bytes exceed --max-bytes, or any
single file exceeds --per-file.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "dist",
    "build",
    "coverage",
}
MAX_FILE_BYTES = 2_000_000
CHARS_PER_TOKEN = 4


def iter_files(paths: list[Path], excludes: list[str]) -> list[Path]:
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
            if any(path.match(glob) for glob in excludes):
                continue
            files.append(path)
    return files


def measure(path: Path) -> tuple[int, int] | None:
    """Return (estimated_tokens, utf8_bytes), or None for binary/oversized files."""
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            return None
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return math.ceil(len(text) / CHARS_PER_TOKEN), size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument(
        "--budget",
        type=int,
        default=60_000,
        help="total token budget for the target slice",
    )
    ap.add_argument(
        "--per-file",
        type=int,
        default=2_500,
        help="per-file token cap",
    )
    ap.add_argument(
        "--max-bytes",
        type=int,
        default=0,
        help="optional total UTF-8 byte cap (0 disables)",
    )
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--exclude", action="append", default=[])
    args = ap.parse_args()

    rows: list[tuple[int, int, Path]] = []
    for path in iter_files([Path(p) for p in args.paths], args.exclude):
        metrics = measure(path)
        if metrics is not None:
            tokens, nbytes = metrics
            rows.append((tokens, nbytes, path))
    rows.sort(reverse=True)

    total_tokens = sum(t for t, _, _ in rows)
    total_bytes = sum(b for _, b, _ in rows)

    print(f"{'tokens':>8s}  {'bytes':>8s}  {'share':>6s}  file")
    for tokens, nbytes, path in rows[: args.top]:
        flag = "!" if tokens > args.per_file else " "
        print(
            f"{tokens:8d}  {nbytes:8d}  {tokens / args.budget:6.1%}  {flag}{path}"
        )
    print(
        f"TOTAL {total_tokens:,d} tokens ({total_bytes:,d} bytes) in "
        f"{len(rows)} files ({total_tokens / args.budget:.1%} of budget "
        f"{args.budget:,d})"
    )

    failed = False
    if total_tokens > args.budget:
        print(
            f"[FAIL] total exceeds token budget by "
            f"{total_tokens - args.budget:,d} tokens"
        )
        failed = True
    if args.max_bytes > 0 and total_bytes > args.max_bytes:
        print(
            f"[FAIL] total exceeds byte cap by "
            f"{total_bytes - args.max_bytes:,d} bytes"
        )
        failed = True
    for tokens, _, path in rows:
        if tokens > args.per_file:
            print(
                f"[FAIL] {path} is {tokens} tokens, over per-file cap "
                f"of {args.per_file}"
            )
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
