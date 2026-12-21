#!/usr/bin/env python3
"""Measure token and byte budgets for instruction and repository slices.

Usage:
  python3 context_budget.py PATH [PATH ...] [--budget N] [--per-file N]
      [--max-bytes N] [--top K] [--exclude GLOB] [--fail-on-skipped]
      [--allow-empty]

Tokens are estimated conservatively as ceil(characters / 4). Exits 1 when
total tokens exceed --budget, total UTF-8 bytes exceed --max-bytes, or any
single file exceeds --per-file. Oversized text files (> 2 MB) are reported as
failures instead of being silently dropped; binary files are counted and
printed, and --fail-on-skipped turns any skipped file into a failure.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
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


@dataclass(frozen=True)
class FileMetrics:
    """单个文件的测量分类：text 正常计量，binary/unreadable 跳过计数，oversized 单独判失败。"""

    kind: str
    tokens: int | None
    nbytes: int


def iter_files(paths: list[Path], excludes: list[str]) -> list[Path]:
    """展开路径列表为待扫描文件；自动跳过依赖/构建目录与 --exclude 匹配项。"""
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


def inspect_file(path: Path) -> FileMetrics:
    """读取文件头部判定二进制/超限，再对文本文件估算 token 与字节数。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(8192)
            if b"\x00" in head:
                return FileMetrics("binary", None, size)
            if size > MAX_FILE_BYTES:
                return FileMetrics("oversized", None, size)
            data = head + handle.read()
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return FileMetrics("binary", None, size)
    except OSError:
        return FileMetrics("unreadable", None, 0)
    return FileMetrics(
        "text", math.ceil(len(text) / CHARS_PER_TOKEN), size
    )


def measure(path: Path) -> tuple[int, int] | None:
    """兼容旧接口：仅正常文本返回 (估算 tokens, UTF-8 字节)；跳过/超限返回 None。"""
    metrics = inspect_file(path)
    if metrics.kind != "text" or metrics.tokens is None:
        return None
    return metrics.tokens, metrics.nbytes


def main() -> int:
    """入口：先做路径存在性校验（缺失 rc=2），再统计预算并对超限/跳过文件判定失败。"""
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
    ap.add_argument(
        "--fail-on-skipped",
        action="store_true",
        help="fail when any binary or unreadable file is skipped",
    )
    ap.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow zero matched files to pass",
    )
    args = ap.parse_args()

    target_paths = [Path(p) for p in args.paths]
    missing = [path for path in target_paths if not path.exists()]
    if missing:
        for path in missing:
            print(f"[FAIL] path not found: {path}")
        print("scanned 0 files")
        return 2

    files = iter_files(target_paths, args.exclude)
    if not files and not args.allow_empty:
        print("[FAIL] no files matched (pass --allow-empty to allow)")
        print("scanned 0 files")
        return 2

    rows: list[tuple[int, int, Path]] = []
    oversized: set[Path] = set()
    binary_count = 0
    unreadable_count = 0
    for path in files:
        metrics = inspect_file(path)
        if metrics.kind == "text" and metrics.tokens is not None:
            rows.append((metrics.tokens, metrics.nbytes, path))
        elif metrics.kind == "oversized":
            # 超限文本无法整文件计量，用保守下界 size/4 计入预算并单独判 FAIL。
            estimated = math.ceil(metrics.nbytes / CHARS_PER_TOKEN)
            rows.append((estimated, metrics.nbytes, path))
            oversized.add(path)
        elif metrics.kind == "binary":
            binary_count += 1
        else:
            unreadable_count += 1
            print(f"[WARN] unreadable: {path}")
    rows.sort(reverse=True)

    total_tokens = sum(t for t, _, _ in rows)
    total_bytes = sum(b for _, b, _ in rows)

    print(f"{'tokens':>8s}  {'bytes':>8s}  {'share':>6s}  file")
    for tokens, nbytes, path in rows[: args.top]:
        flag = "!" if tokens > args.per_file or path in oversized else " "
        print(
            f"{tokens:8d}  {nbytes:8d}  {tokens / args.budget if args.budget else 0:6.1%}  {flag}{path}"
        )
    print(
        f"TOTAL {total_tokens:,d} tokens ({total_bytes:,d} bytes) in "
        f"{len(rows)} files ({total_tokens / args.budget if args.budget else 0:.1%} of budget "
        f"{args.budget:,d})"
    )
    print(f"scanned {len(files)} files")
    print(f"skipped {binary_count} binary files")
    if unreadable_count:
        print(f"skipped {unreadable_count} unreadable files")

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
    for tokens, nbytes, path in rows:
        if path in oversized:
            print(
                f"[FAIL] {path} is {nbytes:,d} bytes, over the "
                f"{MAX_FILE_BYTES:,d}-byte inspection cap"
            )
            failed = True
        if tokens > args.per_file:
            print(
                f"[FAIL] {path} is {tokens} tokens, over per-file cap "
                f"of {args.per_file}"
            )
            failed = True
    if args.fail_on_skipped and (binary_count + unreadable_count) > 0:
        print(
            f"[FAIL] skipped {binary_count + unreadable_count} file(s) "
            f"(--fail-on-skipped)"
        )
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
