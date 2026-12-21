#!/usr/bin/env python3
"""Cross-check MCP server implementations against mcp-tool-policy.json.

Usage:
  python3 policy_check.py [--policy FILE] SERVER.py SERVER.ts [...]

Enforced invariants:
  1. default_decision must be "deny".
  2. Every tool declared in server source appears in the policy, and every
     policy entry has at least one implementation (no silent tool drift).
  3. readOnlyHint in server source matches the policy risk tier
     (read => true, write => false).
  4. Write tools require requires_approval=true and a rate_limit_per_minute.
  5. Every tool declares an explicit output_cap to bound context usage.
  6. Every input parameter in server source is in policy allowed_args.

Exit 1 on any violation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TS_TOOL_RE = re.compile(r'registerTool\(\s*"(\w+)"')
TS_SCHEMA_RE = re.compile(r"inputSchema:\s*\{([^}]*)\}", re.DOTALL)
TS_PARAM_RE = re.compile(r"(\w+)\s*:")
TS_ANNOT_REF = re.compile(r"annotations:\s*(\w+)")
TS_CONST_RE = re.compile(
    r"const (\w+)\s*=\s*\{[^}]*?readOnlyHint:\s*(true|false)[^}]*\}",
    re.DOTALL,
)
PY_TOOL_RE = re.compile(r"@mcp\.tool\(")
PY_CONST_RE = re.compile(
    r"^(\w+)\s*=\s*ToolAnnotations\(([^)]*)\)", re.MULTILINE | re.DOTALL
)
READ_ONLY_RE = {
    ".ts": re.compile(r"readOnlyHint:\s*(true|false)"),
    ".py": re.compile(r"readOnlyHint\s*=\s*(True|False)"),
}

# 策略顶层允许的键；新增字段必须在此登记并由 check_policy 校验，防止拼写错误被静默忽略。
POLICY_TOP_LEVEL_KEYS = {
    "version",
    "server",
    "default_decision",
    "skip_dirs",
    "tools",
}
# 遍历剪枝目录必须覆盖的最小集合（依赖/缓存/构建产物），与两端 guard 默认值一致。
REQUIRED_SKIP_DIRS = (".git", "node_modules", ".venv", "__pycache__", "dist")

# 结构化 output_cap 的字段约定：策略与源码常量都必须覆盖同一组上限。
OUTPUT_CAP_SCHEMA: dict[str, tuple[str, ...]] = {
    "list_files": ("max_entries", "max_bytes"),
    "read_file": ("max_lines", "max_line_bytes", "max_bytes"),
    "search_text": ("max_results", "max_line_bytes", "max_bytes"),
    "run_sql": ("max_chars",),
}
# 工具输出上限字段 -> Python/TypeScript 源码常量名，用于校验“策略值 == 源码常量”。
PY_CAP_CONSTANTS: dict[str, dict[str, str]] = {
    "list_files": {
        "max_entries": "MAX_LIST_ENTRIES",
        "max_bytes": "MAX_LIST_BYTES",
    },
    "read_file": {
        "max_lines": "MAX_READ_LINES",
        "max_line_bytes": "MAX_READ_LINE_BYTES",
        "max_bytes": "MAX_READ_BYTES",
    },
    "search_text": {
        "max_results": "MAX_SEARCH_RESULTS",
        "max_line_bytes": "MAX_SEARCH_LINE_BYTES",
        "max_bytes": "MAX_SEARCH_BYTES",
    },
    "run_sql": {"max_chars": "MAX_SQL_CHARS"},
}
TS_CAP_CONSTANTS: dict[str, dict[str, str]] = {
    "list_files": {"max_entries": "MAX_LIST", "max_bytes": "MAX_LIST_BYTES"},
    "read_file": {
        "max_lines": "MAX_LINES",
        "max_line_bytes": "MAX_LINE_BYTES",
        "max_bytes": "MAX_READ_BYTES",
    },
    "search_text": {
        "max_results": "MAX_SEARCH_RESULTS",
        "max_line_bytes": "MAX_SEARCH_LINE_BYTES",
        "max_bytes": "MAX_SEARCH_BYTES",
    },
    "run_sql": {"max_chars": "MAX_SQL_CHARS"},
}


def read_balanced(text: str, start: int) -> str:
    """Return text inside parentheses starting at start."""
    depth = 0
    for idx in range(start, len(text)):
        if text[idx] == "(":
            depth += 1
        elif text[idx] == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : idx]
    raise SystemExit(f"unbalanced parentheses at offset {start}")


def truth(match: re.Match | None) -> bool | None:
    if match is None:
        return None
    return match.group(1).lower() == "true"


def ts_tools(text: str) -> dict[str, dict]:
    constants = dict(TS_CONST_RE.findall(text))
    literal = READ_ONLY_RE[".ts"]
    tools: dict[str, dict] = {}
    matches = list(TS_TOOL_RE.finditer(text))
    for pos, match in enumerate(matches):
        end = (
            matches[pos + 1].start()
            if pos + 1 < len(matches)
            else len(text)
        )
        chunk = text[match.end() : end]
        read_only = truth(literal.search(chunk))
        if read_only is None:
            named = TS_ANNOT_REF.search(chunk)
            if named:
                read_only = constants.get(named.group(1)) == "true"
        schema = TS_SCHEMA_RE.search(chunk)
        params = TS_PARAM_RE.findall(schema.group(1)) if schema else []
        tools[match.group(1)] = {
            "readOnlyHint": read_only,
            "params": params,
        }
    return tools


def py_tools(text: str) -> dict[str, dict]:
    literal = READ_ONLY_RE[".py"]
    constants = {
        name: truth(literal.search(body))
        for name, body in PY_CONST_RE.findall(text)
    }
    tools: dict[str, dict] = {}
    for match in PY_TOOL_RE.finditer(text):
        decorator = read_balanced(text, match.end() - 1)
        after = text[match.end() + len(decorator) + 1 :]
        def_match = re.match(
            r"\s*(?:@\w[\w.]*\([^)]*\)\s*)*def\s+(\w+)", after
        )
        if not def_match:
            continue
        name = def_match.group(1)
        signature = read_balanced(after, def_match.end())
        params = [
            part.strip().lstrip("*").split(":")[0].split("=")[0].strip()
            for part in signature.split(",")
            if part.strip() and part.strip() != "self"
        ]
        read_only = truth(literal.search(decorator))
        if read_only is None:
            named = re.search(r"annotations\s*=\s*(\w+)", decorator)
            read_only = constants.get(named.group(1)) if named else None
        tools[name] = {"readOnlyHint": read_only, "params": params}
    return tools


def check_policy(policy: dict) -> list[str]:
    """校验策略声明本身：顶层键、默认拒绝、skip_dirs、读写风险一致、写工具审批/限流、结构化输出上限。"""
    problems: list[str] = []
    if policy.get("default_decision") != "deny":
        problems.append("default_decision is not 'deny'")
    for key in sorted(set(policy) - POLICY_TOP_LEVEL_KEYS):
        problems.append(f"unknown top-level policy key: {key}")
    skip_dirs = policy.get("skip_dirs")
    if not isinstance(skip_dirs, list) or not all(
        isinstance(item, str) and item for item in skip_dirs
    ):
        problems.append("skip_dirs must be a list of non-empty directory names")
    else:
        missing_skip = [name for name in REQUIRED_SKIP_DIRS if name not in skip_dirs]
        if missing_skip:
            problems.append(
                f"skip_dirs missing required entries: {', '.join(missing_skip)}"
            )
    for name, rule in policy.get("tools", {}).items():
        if rule.get("risk") not in ("read", "write"):
            problems.append(f"{name}: risk must be 'read' or 'write'")
        if rule.get("readOnlyHint") != (rule.get("risk") == "read"):
            problems.append(f"{name}: readOnlyHint contradicts risk")
        if rule.get("risk") == "write":
            if not rule.get("requires_approval"):
                problems.append(f"{name}: write tool lacks requires_approval")
            if "rate_limit_per_minute" not in rule:
                problems.append(f"{name}: write tool lacks a rate limit")
        cap = rule.get("output_cap")
        if cap is None:
            problems.append(
                f"{name}: no output_cap (unbounded tool output fills the context window)"
            )
            continue
        if not isinstance(cap, dict):
            problems.append(
                f"{name}: output_cap must be an object with numeric caps"
            )
            continue
        expected = OUTPUT_CAP_SCHEMA.get(name)
        if expected is not None:
            missing = [key for key in expected if key not in cap]
            extra = sorted(key for key in cap if key not in expected)
            if missing:
                problems.append(
                    f"{name}: output_cap missing key(s): {', '.join(missing)}"
                )
            if extra:
                problems.append(
                    f"{name}: output_cap has unknown key(s): {', '.join(extra)}"
                )
        for key, value in cap.items():
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                problems.append(
                    f"{name}: output_cap.{key} must be a positive integer"
                )
    return problems


def source_constants(text: str, suffix: str) -> dict[str, int]:
    """提取源码里的整数上限常量，用于与策略 output_cap 做逐项相等校验。"""
    if suffix in (".ts", ".js"):
        pattern = re.compile(r"^const\s+(\w+)\s*=\s*(\d+)\s*;", re.MULTILINE)
    else:
        pattern = re.compile(r"^(\w+)\s*=\s*(\d+)\s*$", re.MULTILINE)
    return {name: int(value) for name, value in pattern.findall(text)}


def check_cap_constants(
    label: str, found: dict[str, dict], policy: dict, suffix: str, text: str
) -> list[str]:
    """校验每个工具的 output_cap 数值与对应源码常量一致，防止策略与运行时漂移。"""
    mapping_by_tool = TS_CAP_CONSTANTS if suffix in (".ts", ".js") else PY_CAP_CONSTANTS
    constants = source_constants(text, suffix)
    problems: list[str] = []
    declared = policy.get("tools", {})
    for name in found:
        rule = declared.get(name, {})
        cap = rule.get("output_cap")
        mapping = mapping_by_tool.get(name)
        if not isinstance(cap, dict) or mapping is None:
            continue
        for key, const_name in mapping.items():
            if key not in cap:
                continue
            if const_name not in constants:
                problems.append(
                    f"{label}: missing output-cap constant {const_name} for {name}.{key}"
                )
            elif constants[const_name] != cap[key]:
                problems.append(
                    f"{label}: {name} output_cap.{key}={cap[key]} but source "
                    f"constant {const_name}={constants[const_name]}"
                )
    return problems


def check_source(
    label: str, found: dict[str, dict], policy: dict, suffix: str = "", text: str = ""
) -> list[str]:
    """校验源码工具声明与策略一致：工具存在、readOnlyHint 匹配、参数在 allowed_args 内。"""
    declared = policy.get("tools", {})
    problems: list[str] = []
    for name, info in found.items():
        rule = declared.get(name)
        if rule is None:
            problems.append(f"{label}: tool '{name}' is not in the policy")
            continue
        if info["readOnlyHint"] is None:
            problems.append(f"{label}: {name} has no readOnlyHint")
        elif info["readOnlyHint"] != rule["readOnlyHint"]:
            problems.append(
                f"{label}: {name} readOnlyHint={info['readOnlyHint']} "
                f"but policy says {rule['readOnlyHint']}"
            )
        allowed = rule["allowed_args"]
        extra = [p for p in info["params"] if p not in allowed]
        if extra:
            problems.append(
                f"{label}: {name} parameter(s) not in allowed_args: "
                f"{', '.join(extra)}"
            )
    if suffix:
        problems.extend(check_cap_constants(label, found, policy, suffix, text))
    return problems


def validate(policy_path: Path, sources: list[Path]) -> list[str]:
    """汇总策略校验与所有服务端源码校验，返回问题列表（空列表表示无漂移）。"""
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    problems = check_policy(policy)
    implemented: set[str] = set()
    for source in sources:
        text = source.read_text(encoding="utf-8")
        found = (
            ts_tools(text)
            if source.suffix in (".ts", ".js")
            else py_tools(text)
        )
        if not found:
            problems.append(f"{source}: no tools declared")
        implemented.update(found)
        problems.extend(
            check_source(str(source), found, policy, source.suffix, text)
        )
    for name in policy.get("tools", {}):
        if name not in implemented:
            problems.append(f"policy entry '{name}' has no implementation")
    return problems


def main() -> int:
    """入口：校验路径存在性（缺失 rc=2），打印工具策略概览并运行漂移检查。"""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--policy", default="mcp-tool-policy.json")
    args = ap.parse_args()

    policy_path = Path(args.policy)
    source_paths = [Path(s) for s in args.sources]
    missing = [p for p in [policy_path, *source_paths] if not p.exists()]
    if missing:
        for path in missing:
            print(f"[FAIL] path not found: {path}")
        print("policy check: missing path")
        return 2
    policy = json.loads(policy_path.read_text(encoding="utf-8"))

    print(
        f"{'tool':12s} {'risk':6s} {'readOnly':8s} {'approval':8s} params"
    )
    for source in source_paths:
        text = source.read_text(encoding="utf-8")
        found = (
            ts_tools(text)
            if source.suffix in (".ts", ".js")
            else py_tools(text)
        )
        for name, info in sorted(found.items()):
            rule = policy.get("tools", {}).get(name, {})
            print(
                f"{name:12s} {rule.get('risk', '?'):6s} "
                f"{str(info['readOnlyHint']):8s} "
                f"{str(bool(rule.get('requires_approval'))):8s} "
                f"{','.join(info['params'])}"
            )

    problems = validate(policy_path, source_paths)
    for line in problems:
        print(f"[FAIL] {line}")
    print(f"policy check: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
