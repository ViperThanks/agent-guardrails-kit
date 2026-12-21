#!/usr/bin/env python3
"""Runtime guard for MCP tools: default-deny, allow-listed arguments,
workspace path confinement, bounded numeric parameters, explicit launcher
approval for write tools, and sliding-window rate limiting.

Library usage:
    from tool_guard import ToolGuard

    guard = ToolGuard.from_path("../mcp-tool-policy.json")
    decision = guard.decide("read_file", {"path": "src/app.ts"})
    if not decision:
        return f"DENIED: {decision.reason}"

All checks execute inside the MCP server process so no client-side prompt
or configuration can widen permissions. The policy file is declarative data
cross-checked against server source in CI by gates/policy-drift/policy_check.py.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

PATH_KEYS = ("path", "root", "file", "directory")
# 路径段白名单：这里必须用 fullmatch，避免 Python 的 `$` 放行以换行结尾的路径段。
SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._ -]+$")
# 策略未提供 skip_dirs 时的默认剪枝目录（依赖/缓存/构建产物）。
DEFAULT_SKIP_DIRS = (".git", "node_modules", ".venv", "__pycache__", "dist")


@dataclass(frozen=True)
class Decision:
    """Outcome of a single tool authorization check."""

    tool: str
    allowed: bool
    reason: str

    def __bool__(self) -> bool:
        return self.allowed


class ToolGuard:
    """在运行时执行声明式最小权限策略（默认拒绝、参数白名单、路径围栏、审批与限流）。"""

    def __init__(
        self,
        policy: dict,
        approved: set[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.server = policy.get("server", "")
        self.default = policy.get("default_decision", "deny")
        if self.default != "deny":
            raise ValueError("default_decision must be 'deny'")
        self.tools = policy.get("tools", {})
        if not self.tools:
            raise ValueError("policy declares no tools")
        skip_dirs = policy.get("skip_dirs", list(DEFAULT_SKIP_DIRS))
        if not isinstance(skip_dirs, list) or not all(
            isinstance(item, str) and item for item in skip_dirs
        ):
            raise ValueError("skip_dirs must be a list of non-empty directory names")
        self._skip_dirs = tuple(skip_dirs)
        self.approved = set(approved or ())
        self._clock = clock
        self._call_log: dict[str, deque[float]] = {}

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        approved: set[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> ToolGuard:
        policy = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(policy, approved=approved, clock=clock)

    def output_cap(self, tool: str) -> dict[str, int]:
        """返回策略里某工具的结构化输出上限；服务端据此裁剪响应，保证策略值真正生效。"""
        rule = self.tools.get(tool)
        if not isinstance(rule, dict):
            return {}
        cap = rule.get("output_cap")
        if not isinstance(cap, dict):
            return {}
        result: dict[str, int] = {}
        for key, value in cap.items():
            if isinstance(value, int) and not isinstance(value, bool):
                result[str(key)] = value
        return result

    def skip_dirs(self) -> tuple[str, ...]:
        """返回策略声明的遍历剪枝目录，供搜索/列目录工具跳过依赖与构建产物。"""
        return self._skip_dirs

    def decide(self, tool: str, args: dict) -> Decision:
        """按策略顺序校验工具调用：未声明工具、多余参数、审批、数值边界、路径围栏、限流。"""
        rule = self.tools.get(tool)
        if rule is None:
            return Decision(tool, False, f"'{tool}' is not in the policy")

        allowed = set(rule.get("allowed_args", []))
        extra = sorted(set(args) - allowed)
        if extra:
            return Decision(
                tool,
                False,
                f"unexpected argument(s): {', '.join(extra)}",
            )

        if rule.get("requires_approval") and tool not in self.approved:
            return Decision(tool, False, f"'{tool}' needs human approval")

        limits = rule.get("arg_limits", {})
        for key, bound in limits.items():
            if key in args and not within_limits(args[key], bound):
                return Decision(
                    tool,
                    False,
                    f"{key}={args[key]!r} outside {bound}",
                )

        for key, value in args.items():
            if key in PATH_KEYS and not self.path_ok(str(value)):
                return Decision(
                    tool,
                    False,
                    f"{key}={value!r} escapes the workspace",
                )

        rate_limit = rule.get("rate_limit_per_minute")
        if rate_limit is not None:
            if not self._consume_rate_slot(tool, int(rate_limit)):
                return Decision(
                    tool,
                    False,
                    f"rate limit exceeded ({rate_limit}/min)",
                )

        return Decision(tool, True, "ok")

    def _consume_rate_slot(self, tool: str, limit: int) -> bool:
        """滑动窗口限流：只保留最近 60 秒内的调用时间戳，被拒绝的调用不会占用配额。"""
        now = self._clock()
        window = self._call_log.setdefault(tool, deque())
        cutoff = now - 60.0
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= limit:
            return False
        window.append(now)
        return True

    @staticmethod
    def path_ok(path: str) -> bool:
        """词法路径围栏：只接受工作区内的相对路径，拒绝绝对路径、`~`、反斜杠、NUL 与逃逸的 `..`。"""
        if not path or path.startswith("~") or "\\" in path or "\x00" in path:
            return False
        pure = PurePosixPath(path)
        if pure.is_absolute():
            return False
        depth: list[str] = []
        for segment in pure.parts:
            if segment in (".", ""):
                continue
            if segment == "..":
                if not depth:
                    return False
                depth.pop()
                continue
            if not SAFE_SEGMENT.fullmatch(segment):
                return False
            depth.append(segment)
        return True


def within_limits(value: object, bound: dict) -> bool:
    """校验数值参数是否为整数且落在策略声明的 min/max 闭区间内（布尔值不算整数）。"""
    if not isinstance(value, int) or isinstance(value, bool):
        return False
    if "min" in bound and value < bound["min"]:
        return False
    if "max" in bound and value > bound["max"]:
        return False
    return True
