#!/usr/bin/env python3
"""Stdlib-only 搜索 worker：由 server.py 以独立子进程启动执行正则匹配。

本模块刻意不导入 mcp SDK 或其他第三方库，使子进程启动成本保持在毫秒级；
入口安装 SIGALRM 看门狗，父进程异常退出（PPID 变化）或超出预算时自杀，
避免灾难性回溯期间留下 100% CPU 的孤儿进程。
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

# 看门狗检查间隔（秒）：父进程死亡后最多半个周期内退出，兼顾响应速度与开销。
WATCHDOG_INTERVAL_SECONDS = 0.5


def truncate_utf8(value: str, max_bytes: int) -> str:
    """按 UTF-8 字节上限截断字符串，丢弃不完整的尾字节，避免产生替换字符 U+FFFD。"""
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def install_watchdog(
    parent_pid: int,
    max_seconds: float,
    interval: float = WATCHDOG_INTERVAL_SECONDS,
) -> None:
    """安装周期 SIGALRM 看门狗：父死或超过预算+1 秒即退出，可打断 re 回溯。"""
    if not hasattr(signal, "setitimer"):
        # 非 POSIX 平台没有 setitimer；保留正常父进程超时 kill 行为。
        return
    started = time.monotonic()

    def _watchdog_tick(signum: int, frame: object) -> None:
        # 父进程退出后子进程会被 PID 1 接管，PPID 变化即说明已成孤儿；
        # 超过 max_seconds + 1 仍未结束也强制终止，防止父进程异常时持续烧 CPU。
        if (
            os.getppid() != parent_pid
            or time.monotonic() - started > max_seconds + 1.0
        ):
            os._exit(1)

    signal.signal(signal.SIGALRM, _watchdog_tick)
    signal.setitimer(signal.ITIMER_REAL, interval, interval)


def search_files(
    root: Path,
    base: Path,
    query: str,
    max_results: int,
    max_line_bytes: int,
    max_file_bytes: int,
    skip_dirs: tuple[str, ...],
) -> list[str]:
    """在 base 下按 skip_dirs 剪枝遍历并逐行匹配；跳过超大、二进制/非 UTF-8 与越界文件。"""
    pattern = re.compile(query)
    skip_set = set(skip_dirs)
    rows: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        # 直接剪枝依赖/缓存/构建目录，避免在 node_modules/.venv 上逐文件 stat。
        dirnames[:] = sorted(
            name for name in dirnames if name not in skip_set
        )
        for name in sorted(filenames):
            file = Path(dirpath) / name
            if not file.is_file():
                continue
            try:
                file.resolve().relative_to(root)
                size = file.stat().st_size
                if size > max_file_bytes:
                    continue
                text = file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            # 含 NUL 的文件视为二进制（与 TypeScript 端 binary file 口径一致）。
            if "\x00" in text:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    rel = file.relative_to(root)
                    cut = truncate_utf8(line, max_line_bytes)
                    rows.append(f"{rel}:{number}:{cut}")
                    if len(rows) >= max_results:
                        return rows
    return rows


def main() -> int:
    """读取 stdin JSON 任务、安装看门狗并执行搜索，只向 stdout 输出一条 JSON 结果。"""
    config = json.loads(sys.stdin.read())
    parent_pid = int(config.get("parent_pid", os.getppid()))
    timeout_seconds = float(config.get("timeout_seconds", 5.0))
    # 看门狗必须在反序列化任务后、进入可能回溯的正则前安装。
    install_watchdog(parent_pid, timeout_seconds)
    try:
        rows = search_files(
            root=Path(config["root"]),
            base=Path(config["base"]),
            query=str(config["query"]),
            max_results=int(config["max_results"]),
            max_line_bytes=int(config["max_line_bytes"]),
            max_file_bytes=int(config["max_file_bytes"]),
            skip_dirs=tuple(config.get("skip_dirs", ())),
        )
        result = {"ok": True, "rows": rows}
    except Exception as exc:  # noqa: BLE001 - 子进程必须把失败原因回传父进程
        result = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
