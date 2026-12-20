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
import re
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tool_guard import ToolGuard  # noqa: E402

DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parent.parent / "mcp-tool-policy.json"
)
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


def _resolve_confined(workspace: Path, rel_path: str) -> Path:
    """Resolve rel_path and reject symlinks or paths escaping workspace."""
    candidate = (workspace / rel_path).resolve()
    try:
        candidate.relative_to(workspace)
    except ValueError as exc:
        raise ToolError(
            f"DENIED: resolved path '{rel_path}' escapes workspace"
        ) from exc
    return candidate


def build_server(guard: ToolGuard, workspace: Path) -> FastMCP:
    root = workspace.resolve()
    mcp = FastMCP(guard.server or "repo-inspector")

    def enforce(tool: str, args: dict) -> None:
        """Raise ToolError unless ToolGuard permits the call."""
        decision = guard.decide(tool, args)
        if not decision:
            raise ToolError(f"DENIED [{tool}]: {decision.reason}")

    @mcp.tool(annotations=READ_ONLY)
    def list_files(path: str = ".", glob: str = "**/*") -> str:
        """List files under PATH matching GLOB (at most 200 entries)."""
        enforce("list_files", {"path": path, "glob": glob})
        base = _resolve_confined(root, path)
        if not base.exists():
            return f"ERROR: path does not exist: {path}"
        hits = sorted(
            p
            for p in base.glob(glob)
            if p.is_file() and ".git" not in p.parts
        )
        confined = []
        for entry in hits:
            try:
                entry.resolve().relative_to(root)
                confined.append(str(entry.relative_to(root)))
            except ValueError:
                continue
        listing = confined[:200]
        if len(confined) > 200:
            listing.append(f"... {len(confined) - 200} more (narrow GLOB)")
        return "\n".join(listing) or "no files"

    @mcp.tool(annotations=READ_ONLY)
    def read_file(path: str, start: int = 1, end: int = 200) -> str:
        """Return lines START..END of PATH (END is capped at 400)."""
        enforce("read_file", {"path": path, "start": start, "end": end})
        target = _resolve_confined(root, path)
        if not target.is_file():
            # Directories, FIFOs, sockets and devices: reading a FIFO would block the
            # tool call forever, so only regular files reach read_text().
            return f"ERROR: not a regular file: {path}"
        try:
            lines = target.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            return f"ERROR: {exc.__class__.__name__} reading {path}"
        if start > len(lines):
            return f"ERROR: START={start} beyond {len(lines)} lines"
        selected = lines[start - 1 : end]
        return "\n".join(
            f"{start + i:5d}  {line}" for i, line in enumerate(selected)
        )

    @mcp.tool(annotations=READ_ONLY)
    def search_text(
        query: str, path: str = ".", max_results: int = 20
    ) -> str:
        """Regex-search file contents under PATH. Returns file:line:text rows."""
        enforce(
            "search_text",
            {"query": query, "path": path, "max_results": max_results},
        )
        try:
            pattern = re.compile(query)
        except re.error as exc:
            return f"ERROR: invalid regex: {exc}"
        base = _resolve_confined(root, path)
        if not base.exists():
            return f"ERROR: path does not exist: {path}"
        rows: list[str] = []
        for file in sorted(base.rglob("*")):
            if not file.is_file() or ".git" in file.parts:
                continue
            try:
                file.resolve().relative_to(root)
                lines = file.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            for number, line in enumerate(lines, 1):
                if pattern.search(line):
                    rel = file.relative_to(root)
                    rows.append(f"{rel}:{number}:{line[:160]}")
                    if len(rows) >= max_results:
                        return "\n".join(rows)
        return "\n".join(rows) or "no matches"

    @mcp.tool(annotations=READ_WRITE)
    def run_sql(sql: str) -> str:
        """Execute one SQL statement against the application database.

        Requires explicit launcher approval: --approved run_sql.
        Replace the stub body with a parameterized database client call.
        """
        enforce("run_sql", {"sql": sql})
        return f"EXECUTED (approved): {sql[:120]}"

    return mcp


def main() -> None:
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
