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
# fullmatch is used on purpose: with match(), `$` would also accept a segment that ends in a newline.
SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._ -]+$")


@dataclass(frozen=True)
class Decision:
    """Outcome of a single tool authorization check."""

    tool: str
    allowed: bool
    reason: str

    def __bool__(self) -> bool:
        return self.allowed


class ToolGuard:
    """Enforce a declarative least-privilege MCP tool policy at runtime."""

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

    def decide(self, tool: str, args: dict) -> Decision:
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
        """Accept only relative paths made of safe segments that remain inside
        the workspace (no absolute paths, no '~', no backslashes, no escaping '..')."""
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
    if not isinstance(value, int) or isinstance(value, bool):
        return False
    if "min" in bound and value < bound["min"]:
        return False
    if "max" in bound and value > bound["max"]:
        return False
    return True
