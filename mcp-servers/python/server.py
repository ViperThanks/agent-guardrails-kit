#!/usr/bin/env python3
"""Least-privilege MCP server (stdio transport) confined to one workspace.

Every tool call passes through tool_guard.ToolGuard and the declarative policy
in mcp-tool-policy.json before touching the filesystem. Denied calls raise
ToolError (returned to the MCP client with isError=true).

Read tools are lexically and symlink-confined to the workspace root and return
bounded output. Write tools require explicit launcher approval via --approved,
preventing clients or prompts from self-granting elevated privileges.

Run:
  python3 server.py --workspace /path/to/repo
  python3 server.py --workspace /path/to/repo --approved run_sql
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

sys.path.insert(0, str(Path(__file__).resolve().parent))
from search_worker import truncate_utf8  # noqa: E402
from tool_guard import ToolGuard  # noqa: E402

DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parent.parent / "mcp-tool-policy.json"
)
SEARCH_WORKER_PATH = Path(__file__).resolve().parent / "search_worker.py"
READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
READ_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)

# 输出上限常量：必须与 mcp-tool-policy.json 的 output_cap 完全一致，
# gates/policy-drift/policy_check.py 会在 CI 中校验二者不漂移；运行时优先消费策略值。
MAX_LIST_ENTRIES = 200
MAX_LIST_BYTES = 65536
MAX_READ_LINES = 400
MAX_READ_LINE_BYTES = 2000
MAX_READ_BYTES = 65536
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_LINE_BYTES = 160
MAX_SEARCH_BYTES = 65536
MAX_SQL_CHARS = 120

# 单文件大小上限：超过 2 MB 的文件不整文件读入内存，防止撑爆 server RSS。
MAX_FILE_BYTES = 2_000_000
# 搜索查询安全阈值：超长表达式/嵌套量词直接拒绝，独立 stdlib 子进程硬超时（秒）。
MAX_QUERY_CHARS = 200
SEARCH_TIMEOUT_SECONDS = 5.0


def _truncate_line(line: str, max_bytes: int) -> str:
    """截断超长单行并标记被省略的 UTF-8 字节数（压缩产物单行不能原样回传上下文）。"""
    encoded = line.encode("utf-8")
    if len(encoded) <= max_bytes:
        return line
    cut = encoded[:max_bytes].decode("utf-8", errors="ignore")
    omitted = len(encoded) - len(cut.encode("utf-8"))
    return f"{cut}…[+{omitted} bytes]"


def _join_with_byte_cap(lines: list[str], max_bytes: int, sep: str = "\n") -> str:
    """按 UTF-8 字节上限拼接响应；超限时在安全位置停止并附加截断标记。"""
    parts: list[str] = []
    used = 0
    sep_bytes = len(sep.encode("utf-8"))
    for line in lines:
        line_bytes = len(line.encode("utf-8"))
        extra = line_bytes + (sep_bytes if parts else 0)
        if used + extra > max_bytes:
            marker = "…[truncated: output byte cap reached]"
            marker_bytes = len(marker.encode("utf-8"))
            if not parts:
                return truncate_utf8(line, max_bytes)
            if used + sep_bytes + marker_bytes <= max_bytes:
                parts.append(marker)
            break
        parts.append(line)
        used += extra
    return sep.join(parts)


def _has_nested_quantifiers(pattern: str) -> bool:
    """启发式拒绝嵌套量词（如 (a+)+、(.*)*），这些结构会触发指数级正则回溯。"""
    stack: list[bool] = []
    escaped = False
    in_class = False
    for idx, ch in enumerate(pattern):
        if escaped:
            # 反斜杠后的下一个字符按字面量处理，跳过转义状态。
            escaped = False
            continue
        if ch == "\\":
            # 遇到反斜杠进入转义状态，避免把转义括号误判为分组。
            escaped = True
            continue
        if in_class:
            # 字符类 [...] 内部的括号/量词不构成分组结构，直到 ] 才恢复解析。
            if ch == "]":
                in_class = False
            continue
        if ch == "[":
            in_class = True
            continue
        if ch == "(":
            stack.append(False)
            continue
        if ch == ")":
            # 弹栈得到当前分组内部是否含量词；若右括号后紧跟外层量词，说明出现嵌套量词。
            inner = stack.pop() if stack else False
            nxt = pattern[idx + 1] if idx + 1 < len(pattern) else ""
            if inner and nxt in ("+", "*", "{"):
                return True
            if stack:
                # 否则把当前分组的量词信息向父分组传播，保证 ((a+))+ 也能被识别。
                stack[-1] = stack[-1] or inner or nxt in ("+", "*", "{")
            continue
        if ch in ("+", "*", "{") and stack:
            stack[-1] = True
    return False


def _validate_search_query(query: str) -> str | None:
    """返回错误文本表示查询被拒绝；None 表示长度与复杂度预检通过。"""
    if len(query) > MAX_QUERY_CHARS:
        return f"query exceeds {MAX_QUERY_CHARS} characters"
    if _has_nested_quantifiers(query):
        return "unsafe regex: nested quantifiers are not allowed"
    return None


def _run_search(
    root: Path,
    base: Path,
    query: str,
    max_results: int,
    max_line_bytes: int,
    max_file_bytes: int,
    skip_dirs: tuple[str, ...],
) -> tuple[bool, list[str] | str]:
    """用 stdlib-only 独立脚本执行搜索；5 秒硬超时，失败/超时返回错误文本。"""
    payload = json.dumps(
        {
            "root": str(root),
            "base": str(base),
            "query": query,
            "max_results": max_results,
            "max_line_bytes": max_line_bytes,
            "max_file_bytes": max_file_bytes,
            "skip_dirs": list(skip_dirs),
            "parent_pid": os.getpid(),
            "timeout_seconds": SEARCH_TIMEOUT_SECONDS,
        }
    )
    proc = subprocess.Popen(
        [sys.executable, str(SEARCH_WORKER_PATH)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        try:
            stdout, _ = proc.communicate(payload, timeout=SEARCH_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return False, f"search timed out after {SEARCH_TIMEOUT_SECONDS:g}s"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if proc.returncode != 0:
        return False, f"search worker exited with code {proc.returncode}"
    if not stdout.strip():
        return False, "search worker exited without a result"
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return False, "search worker returned invalid JSON"
    if not isinstance(data, dict) or not data.get("ok"):
        error = data.get("error") if isinstance(data, dict) else None
        return False, str(error or "search failed")
    rows = data.get("rows")
    return True, rows if isinstance(rows, list) else []


def _resolve_confined(workspace: Path, rel_path: str) -> Path:
    """realpath 路径围栏：解析 rel_path 并拒绝逃出 workspace 的路径与符号链接。"""
    candidate = (workspace / rel_path).resolve()
    try:
        candidate.relative_to(workspace)
    except ValueError as exc:
        raise ToolError(
            f"DENIED: resolved path '{rel_path}' escapes workspace"
        ) from exc
    return candidate


def build_server(guard: ToolGuard, workspace: Path) -> FastMCP:
    """构建 MCP server：所有工具先过 ToolGuard，再在 realpath 围栏内执行并裁剪输出。"""
    root = workspace.resolve()
    mcp = FastMCP(guard.server or "repo-inspector")

    def enforce(tool: str, args: dict) -> None:
        """调用 ToolGuard，拒绝时抛出 ToolError（客户端收到 isError=true）。"""
        decision = guard.decide(tool, args)
        if not decision:
            raise ToolError(f"DENIED [{tool}]: {decision.reason}")

    @mcp.tool(annotations=READ_ONLY)
    def list_files(path: str = ".", glob: str = "**/*") -> str:
        """List files under PATH matching GLOB (at most 200 entries)."""
        # 职责：列目录并只返回工作区真实路径命中的条目，条数与字节上限取自策略 output_cap。
        enforce("list_files", {"path": path, "glob": glob})
        caps = guard.output_cap("list_files")
        max_entries = int(caps.get("max_entries", MAX_LIST_ENTRIES))
        max_bytes = int(caps.get("max_bytes", MAX_LIST_BYTES))
        skip_dir_set = set(guard.skip_dirs())
        base = _resolve_confined(root, path)
        if not base.exists():
            return f"ERROR: path does not exist: {path}"
        hits = sorted(p for p in base.glob(glob) if p.is_file())
        confined = []
        for entry in hits:
            try:
                # 仅在相对 base 向下遍历时剪枝；显式传入的路径视为用户意图，不按 skip_dirs 过滤。
                rel_from_base = entry.relative_to(base)
                if any(part in skip_dir_set for part in rel_from_base.parts):
                    continue
                rel = entry.relative_to(root)
                entry.resolve().relative_to(root)
                confined.append(str(rel))
            except ValueError:
                continue
        listing = confined[:max_entries]
        if len(confined) > max_entries:
            listing.append(f"... {len(confined) - max_entries} more (narrow GLOB)")
        return _join_with_byte_cap(listing, max_bytes) or "no files"

    @mcp.tool(annotations=READ_ONLY)
    def read_file(path: str, start: int = 1, end: int = 200) -> str:
        """Return lines START..END of PATH (END is capped at 400)."""
        # 职责：按策略上限流式读取指定行范围；超 2 MB 文件直接报错，单行与整响应均按字节截断。
        enforce("read_file", {"path": path, "start": start, "end": end})
        caps = guard.output_cap("read_file")
        max_lines = int(caps.get("max_lines", MAX_READ_LINES))
        max_line_bytes = int(caps.get("max_line_bytes", MAX_READ_LINE_BYTES))
        max_bytes = int(caps.get("max_bytes", MAX_READ_BYTES))
        target = _resolve_confined(root, path)
        if not target.is_file():
            # 目录、FIFO、socket、设备等非普通文件直接拒绝：
            # 读取 FIFO 会永久阻塞工具调用，只有普通文件才进入流式读取。
            return f"ERROR: not a regular file: {path}"
        try:
            size = target.stat().st_size
        except OSError as exc:
            return f"ERROR: {exc.__class__.__name__} reading {path}"
        if size > MAX_FILE_BYTES:
            return f"ERROR: file exceeds {MAX_FILE_BYTES} bytes: {path}"
        limit_end = min(end, max_lines)
        if limit_end < start:
            return ""
        selected: list[str] = []
        lines_seen = 0
        try:
            # 流式按行读取到 end 即停，不把整文件读进内存；先按字节检查 NUL，
            # 再做严格 UTF-8 解码，保证 binary/invalid 的判定顺序与 TypeScript 端一致。
            with target.open("rb") as handle:
                for number, raw_bytes in enumerate(handle, 1):
                    lines_seen = number
                    if b"\x00" in raw_bytes:
                        return f"ERROR: binary file: {path}"
                    try:
                        raw = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError:
                        return f"ERROR: UnicodeDecodeError reading {path}"
                    if number < start:
                        continue
                    selected.append(
                        _truncate_line(raw.rstrip("\r\n"), max_line_bytes)
                    )
                    if number >= limit_end:
                        break
        except OSError as exc:
            return f"ERROR: {exc.__class__.__name__} reading {path}"
        if lines_seen < start:
            return f"ERROR: START={start} beyond {lines_seen} lines"
        formatted = [
            f"{start + i:5d}  {line}" for i, line in enumerate(selected)
        ]
        return _join_with_byte_cap(formatted, max_bytes)

    @mcp.tool(annotations=READ_ONLY)
    def search_text(
        query: str, path: str = ".", max_results: int = 20
    ) -> str:
        """Regex-search file contents under PATH. Returns file:line:text rows."""
        # 职责：先做查询长度/嵌套量词预检，再把真正匹配放到可超时强杀的子进程中执行。
        enforce(
            "search_text",
            {"query": query, "path": path, "max_results": max_results},
        )
        invalid = _validate_search_query(query)
        if invalid is not None:
            return f"ERROR: {invalid}"
        try:
            re.compile(query)
        except re.error as exc:
            return f"ERROR: invalid regex: {exc}"
        caps = guard.output_cap("search_text")
        cap_results = int(caps.get("max_results", MAX_SEARCH_RESULTS))
        max_line_bytes = int(caps.get("max_line_bytes", MAX_SEARCH_LINE_BYTES))
        max_bytes = int(caps.get("max_bytes", MAX_SEARCH_BYTES))
        base = _resolve_confined(root, path)
        if not base.exists():
            return f"ERROR: path does not exist: {path}"
        ok, payload = _run_search(
            root,
            base,
            query,
            min(max_results, cap_results),
            max_line_bytes,
            MAX_FILE_BYTES,
            guard.skip_dirs(),
        )
        if not ok:
            return f"ERROR: {payload}"
        rows = payload if isinstance(payload, list) else []
        return _join_with_byte_cap(rows, max_bytes) or "no matches"

    @mcp.tool(annotations=READ_WRITE)
    def run_sql(sql: str) -> str:
        """Execute one SQL statement against the application database.

        Requires explicit launcher approval: --approved run_sql.
        Replace the stub body with a parameterized database client call.
        """
        # 职责：写工具必须经启动参数显式审批，并且输出按策略 max_chars 截断。
        enforce("run_sql", {"sql": sql})
        caps = guard.output_cap("run_sql")
        max_chars = int(caps.get("max_chars", MAX_SQL_CHARS))
        return f"EXECUTED (approved): {sql[:max_chars]}"

    return mcp


def main() -> None:
    """入口：解析启动参数（策略路径/工作区/审批工具）并以 stdio 传输启动 MCP server。"""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY_PATH),
        help="path to mcp-tool-policy.json",
    )
    ap.add_argument(
        "--workspace",
        default=".",
        help="sandbox root directory (default: current directory)",
    )
    ap.add_argument(
        "--approved",
        nargs="*",
        default=[],
        help="write tools approved for this session",
    )
    args = ap.parse_args()
    approved: set[str] = set()
    for item in args.approved:
        approved.update(part for part in item.split(",") if part)
    guard = ToolGuard.from_path(args.policy, approved=approved)
    workspace = Path(args.workspace).resolve()
    build_server(guard, workspace).run(transport="stdio")


if __name__ == "__main__":
    main()
