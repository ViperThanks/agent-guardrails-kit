#!/usr/bin/env python3
"""End-to-end stdio JSON-RPC integration tests for the Python MCP server."""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PYTHON_DIR.parent.parent
SERVER_SCRIPT = PYTHON_DIR / "server.py"
POLICY_PATH = PYTHON_DIR.parent / "mcp-tool-policy.json"


class StdioMcpClient:
    """Minimal newline-delimited JSON-RPC client over MCP stdio transport."""

    def __init__(self, command: list[str]) -> None:
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._next_id = 1

    def request(
        self, method: str, params: dict | None = None, timeout: float | None = None
    ) -> dict:
        """Send one request and wait for its reply; `timeout` (POSIX only) turns a
        server that never answers into a test failure instead of a hung suite."""
        req_id = self._next_id
        self._next_id += 1
        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        while True:
            if timeout is not None:
                ready, _, _ = select.select([self.proc.stdout], [], [], timeout)
                if not ready:
                    raise TimeoutError(
                        f"no reply to {method} within {timeout:.0f}s (server blocked?)"
                    )
            line = self.proc.stdout.readline()
            if not line:
                stderr = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(
                    f"MCP server closed stdout unexpectedly. stderr:\n{stderr}"
                )
            msg = json.loads(line)
            if msg.get("id") == req_id:
                return msg

    def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def initialize(self) -> dict:
        resp = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "verify-client", "version": "0.1.0"},
            },
        )
        self.notify("notifications/initialized", {})
        return resp

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.terminate()
        self.proc.wait(timeout=5)
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()


class PythonMcpStdioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        (self.workspace / "src").mkdir()
        (self.workspace / "src" / "hello.txt").write_text(
            "alpha\nbeta needle\ngamma\n", encoding="utf-8"
        )
        self.outside = tempfile.NamedTemporaryFile(
            mode="w", delete=False, encoding="utf-8"
        )
        self.outside.write("top-secret\n")
        self.outside.close()
        (self.workspace / "escape_link.txt").symlink_to(self.outside.name)

    def tearDown(self) -> None:
        Path(self.outside.name).unlink(missing_ok=True)
        self.tmp.cleanup()

    def _spawn(self, extra_args: list[str] | None = None) -> StdioMcpClient:
        cmd = [
            sys.executable,
            str(SERVER_SCRIPT),
            "--policy",
            str(POLICY_PATH),
            "--workspace",
            str(self.workspace),
        ]
        if extra_args:
            cmd.extend(extra_args)
        client = StdioMcpClient(cmd)
        init_resp = client.initialize()
        self.assertIn("result", init_resp)
        return client

    def test_stdio_read_tools_and_denials(self) -> None:
        client = self._spawn()
        try:
            listed = client.request("tools/list", {})
            names = sorted(t["name"] for t in listed["result"]["tools"])
            self.assertEqual(
                names, ["list_files", "read_file", "run_sql", "search_text"]
            )

            files_resp = client.request(
                "tools/call",
                {"name": "list_files", "arguments": {"path": "."}},
            )
            files_text = files_resp["result"]["content"][0]["text"]
            self.assertFalse(files_resp["result"].get("isError", False))
            self.assertIn("src/hello.txt", files_text)
            self.assertNotIn("escape_link.txt", files_text)

            read_resp = client.request(
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"path": "src/hello.txt", "start": 1, "end": 2},
                },
            )
            read_text = read_resp["result"]["content"][0]["text"]
            self.assertFalse(read_resp["result"].get("isError", False))
            self.assertIn("beta needle", read_text)

            search_resp = client.request(
                "tools/call",
                {
                    "name": "search_text",
                    "arguments": {"query": "needle", "path": "src"},
                },
            )
            search_text = search_resp["result"]["content"][0]["text"]
            self.assertFalse(search_resp["result"].get("isError", False))
            self.assertIn("src/hello.txt:2:beta needle", search_text)

            traversal = client.request(
                "tools/call",
                {"name": "read_file", "arguments": {"path": "../etc/passwd"}},
            )
            self.assertTrue(traversal["result"]["isError"])
            self.assertIn(
                "DENIED", traversal["result"]["content"][0]["text"]
            )

            symlink_escape = client.request(
                "tools/call",
                {"name": "read_file", "arguments": {"path": "escape_link.txt"}},
            )
            self.assertTrue(symlink_escape["result"]["isError"])
            self.assertIn(
                "DENIED", symlink_escape["result"]["content"][0]["text"]
            )

            unapproved_sql = client.request(
                "tools/call",
                {"name": "run_sql", "arguments": {"sql": "SELECT 1"}},
            )
            self.assertTrue(unapproved_sql["result"]["isError"])
            self.assertIn(
                "needs human approval",
                unapproved_sql["result"]["content"][0]["text"],
            )
        finally:
            client.close()

    def test_stdio_approved_write_tool_and_rate_limit(self) -> None:
        client = self._spawn(["--approved", "run_sql"])
        try:
            for idx in range(5):
                resp = client.request(
                    "tools/call",
                    {"name": "run_sql", "arguments": {"sql": f"SELECT {idx}"}},
                )
                self.assertFalse(resp["result"].get("isError", False))
                self.assertIn(
                    f"EXECUTED (approved): SELECT {idx}",
                    resp["result"]["content"][0]["text"],
                )

            throttled = client.request(
                "tools/call",
                {"name": "run_sql", "arguments": {"sql": "SELECT 6"}},
            )
            self.assertTrue(throttled["result"]["isError"])
            self.assertIn(
                "rate limit exceeded",
                throttled["result"]["content"][0]["text"],
            )
        finally:
            client.close()


class AdversarialWorkspaceTests(unittest.TestCase):
    """Escapes, special files, output caps and bursts against the real stdio server.
    The same scenario runs on Linux and macOS, so a parity regression fails on both."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.outside = Path(tempfile.mkdtemp(prefix="agk-outside-"))
        (self.outside / "secret.txt").write_text(
            "top-secret-token\n" * 3, encoding="utf-8"
        )
        (self.outside / "outside_dir").mkdir()
        (self.outside / "outside_dir" / "secret2.txt").write_text(
            "another-secret\n", encoding="utf-8"
        )
        src = self.workspace / "src"
        src.mkdir()
        (src / "hello.txt").write_text(
            "alpha\nbeta needle\ngamma\n", encoding="utf-8"
        )
        many = self.workspace / "many"
        many.mkdir()
        for i in range(500):
            (many / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
        (self.workspace / "big.txt").write_text(
            "".join(f"line {i}\n" for i in range(1000)), encoding="utf-8"
        )
        (self.workspace / "wide.txt").write_text(
            "needle " + "x" * 500 + "\n", encoding="utf-8"
        )
        (self.workspace / "matches.txt").write_text(
            "needle\n" * 200, encoding="utf-8"
        )
        (self.workspace / "file_link.txt").symlink_to(self.outside / "secret.txt")
        (self.workspace / "dir_link").symlink_to(self.outside / "outside_dir")
        (self.workspace / "chain2.txt").symlink_to(self.outside / "secret.txt")
        (self.workspace / "chain1.txt").symlink_to(self.workspace / "chain2.txt")
        (self.workspace / "loop_b").symlink_to(self.workspace / "loop_a")
        (self.workspace / "loop_a").symlink_to(self.workspace / "loop_b")
        (self.workspace / "inside_link.txt").symlink_to(src / "hello.txt")
        os.mkfifo(self.workspace / "pipe")

    def tearDown(self) -> None:
        self.tmp.cleanup()
        shutil.rmtree(self.outside, ignore_errors=True)

    def _spawn(
        self,
        extra_args: list[str] | None = None,
        policy: Path = POLICY_PATH,
    ) -> StdioMcpClient:
        """启动测试用 stdio server；可替换 policy 以验证 output_cap 真正被运行时消费。"""
        cmd = [
            sys.executable,
            str(SERVER_SCRIPT),
            "--policy",
            str(policy),
            "--workspace",
            str(self.workspace),
            *(extra_args or []),
        ]
        client = StdioMcpClient(cmd)
        self.assertIn("result", client.initialize())
        return client

    def _call(
        self, client: StdioMcpClient, name: str, args: dict, timeout: float | None = None
    ) -> tuple[bool, str]:
        resp = client.request(
            "tools/call", {"name": name, "arguments": args}, timeout=timeout
        )
        self.assertIn("result", resp, resp)
        return bool(resp["result"].get("isError", False)), resp["result"]["content"][0]["text"]

    def test_symlink_escapes_are_refused_by_every_read_tool(self) -> None:
        client = self._spawn()
        try:
            for path in ("file_link.txt", "chain1.txt", "chain2.txt", "dir_link/secret2.txt"):
                is_error, text = self._call(client, "read_file", {"path": path})
                self.assertTrue(is_error, path)
                self.assertIn("DENIED", text)
                self.assertNotIn("secret-token", text)
            for path in ("dir_link", "dir_link/", "./dir_link"):
                is_error, text = self._call(client, "list_files", {"path": path})
                self.assertTrue(is_error, path)
                self.assertIn("DENIED", text)
                is_error, text = self._call(
                    client, "search_text", {"query": "secret", "path": path}
                )
                self.assertTrue(is_error, path)
                self.assertIn("DENIED", text)
            # Symlink loops must be refused promptly (never hang) and never leak.
            for path in ("loop_a", "loop_a/hello.txt"):
                is_error, text = self._call(client, "read_file", {"path": path}, timeout=10)
                self.assertTrue(is_error or text.startswith("ERROR"), text)
                self.assertNotIn("secret", text)
            # The 200-entry cap is filled by many/* before src/, so inspect the two roots separately.
            _, top = self._call(client, "list_files", {"path": "."})
            self.assertIn("inside_link.txt", top)   # resolves inside the workspace: allowed
            self.assertTrue(top.startswith("big.txt\ninside_link.txt\nmany/f000.txt"), top[:60])
            _, src_listing = self._call(client, "list_files", {"path": "src"})
            self.assertEqual(src_listing, "src/hello.txt")   # entries are workspace-relative
            for listing in (top, src_listing):
                for name in (
                    "file_link.txt",
                    "chain1.txt",
                    "chain2.txt",
                    "loop_a",
                    "loop_b",
                    "pipe",
                ):
                    self.assertNotIn(name + "\n", listing + "\n")
            _, found = self._call(client, "search_text", {"query": "secret", "path": "."})
            self.assertEqual(found, "no matches")
            # A glob may wander lexically (pathlib accepts ".." parts); every hit is still
            # realpath-confined, so nothing outside the workspace can ever be listed.
            for glob in ("../**/*", "/**/*", "../*", "src/../*"):
                _, listing = self._call(client, "list_files", {"path": ".", "glob": glob}, timeout=10)
                self.assertNotIn("secret", listing, glob)
        finally:
            client.close()

    def test_special_files_are_refused_without_blocking(self) -> None:
        client = self._spawn()
        try:
            # Before the regular-file check this read blocked on the FIFO forever.
            is_error, text = self._call(client, "read_file", {"path": "pipe"}, timeout=10)
            self.assertTrue(is_error or text.startswith("ERROR"), text)
            self.assertIn("not a regular file", text)
            is_error, text = self._call(client, "read_file", {"path": "."}, timeout=10)
            self.assertIn("not a regular file", text)
        finally:
            client.close()

    def test_output_caps_hold_against_oversized_requests(self) -> None:
        client = self._spawn(["--approved", "run_sql"])
        try:
            _, page = self._call(
                client, "read_file", {"path": "big.txt", "start": 1, "end": 400}
            )
            lines = page.split("\n")
            self.assertEqual(len(lines), 400)
            self.assertTrue(lines[0].endswith("line 0"), lines[0])
            self.assertTrue(lines[-1].endswith("line 399"), lines[-1])
            for args in (
                {"path": "big.txt", "end": 100000},
                {"path": "big.txt", "start": 1000000},
                {"path": "big.txt", "start": 0, "end": 400},
            ):
                is_error, text = self._call(client, "read_file", args)
                self.assertTrue(is_error, str(args))
                self.assertIn("outside", text)
            _, listing = self._call(client, "list_files", {"path": "many"})
            entries = [line for line in listing.split("\n") if line.endswith(".txt")]
            self.assertEqual(len(entries), 200)
            self.assertLessEqual(len(listing.split("\n")), 201)
            is_error, text = self._call(
                client, "search_text", {"query": "needle", "path": ".", "max_results": 1000}
            )
            self.assertTrue(is_error)
            self.assertIn("outside", text)
            _, rows = self._call(
                client, "search_text", {"query": "needle", "path": ".", "max_results": 50}
            )
            self.assertEqual(len(rows.split("\n")), 50)
            self.assertEqual(rows.count("matches.txt:"), 49)
            self.assertEqual(rows.count("inside_link.txt:"), 1)
            _, wide = self._call(
                client, "search_text", {"query": "^needle x{100}", "path": ".", "max_results": 5}
            )
            wide_row = wide.split("\n")[0]
            self.assertTrue(wide_row.startswith("wide.txt:1:"), wide_row)
            self.assertEqual(len(wide_row.split(":", 2)[2]), 160)
            is_error, sql_out = self._call(
                client, "run_sql", {"sql": "SELECT " + "x" * 1000}
            )
            self.assertFalse(is_error)
            self.assertEqual(len(sql_out), len("EXECUTED (approved): ") + 120)
        finally:
            client.close()

    def test_rate_limit_burst_over_stdio_admits_exactly_five(self) -> None:
        client = self._spawn(["--approved", "run_sql"])
        try:
            outcomes = [
                self._call(client, "run_sql", {"sql": f"SELECT {i}"}) for i in range(40)
            ]
            allowed = [text for is_error, text in outcomes if not is_error]
            throttled = [text for is_error, text in outcomes if is_error]
            self.assertEqual(len(allowed), 5)
            self.assertEqual(len(throttled), 35)
            self.assertTrue(all("rate limit exceeded" in text for text in throttled))
        finally:
            client.close()

    def test_unapproved_write_tool_is_refused_whatever_the_payload(self) -> None:
        client = self._spawn()
        wrong = self._spawn(["--approved", "list_files"])  # approving a read tool grants nothing else
        try:
            for args in ({"sql": "DROP TABLE orders"}, {"sql": ""}, {"sql": "x" * 5000}):
                is_error, text = self._call(client, "run_sql", args)
                self.assertTrue(is_error, str(args)[:40])
                self.assertIn("needs human approval", text)
                is_error, text = self._call(wrong, "run_sql", args)
                self.assertTrue(is_error)
                self.assertIn("needs human approval", text)
            # An undeclared argument is dropped by the SDK before the guard sees it; the call
            # must still be refused (never silently widened).
            is_error, text = self._call(client, "run_sql", {"sql": "SELECT 1", "path": "."})
            self.assertTrue(is_error)
            self.assertIn("DENIED", text)
        finally:
            client.close()
            wrong.close()

    def test_trailing_newline_path_is_denied(self) -> None:
        client = self._spawn()
        try:
            is_error, text = self._call(client, "read_file", {"path": "src/hello.txt\n"})
            self.assertTrue(is_error, text)
            self.assertIn("DENIED", text)
            is_error, text = self._call(client, "list_files", {"path": "src\n"})
            self.assertTrue(is_error, text)
            self.assertIn("DENIED", text)
        finally:
            client.close()

    def test_read_file_enforces_file_size_line_and_response_byte_caps(self) -> None:
        """阻断 B1：5 MB 单行/100 MB 稀疏文件必须被拒，普通大文件也按单行与整响应字节裁剪。"""
        (self.workspace / "huge_single.txt").write_bytes(b"x" * 5_000_000)
        (self.workspace / "oversized_needle.txt").write_text(
            "UNIQUE_OVERSIZED_MARKER\n" + "z" * 2_000_100, encoding="utf-8"
        )
        (self.workspace / "long_single.txt").write_text(
            "x" * 100_000 + "\n", encoding="utf-8"
        )
        (self.workspace / "many_long.txt").write_text(
            "".join("y" * 3000 + "\n" for _ in range(400)), encoding="utf-8"
        )
        with open(self.workspace / "sparse.txt", "wb") as handle:
            handle.truncate(100_000_000)
        client = self._spawn()
        try:
            for path in ("huge_single.txt", "oversized_needle.txt", "sparse.txt"):
                is_error, body = self._call(
                    client, "read_file", {"path": path, "start": 1, "end": 400}, timeout=10
                )
                self.assertTrue(is_error or body.startswith("ERROR:"), body[:120])
                self.assertIn("file exceeds", body)
                self.assertLess(len(body), 200)

            _, single = self._call(
                client, "read_file", {"path": "long_single.txt", "start": 1, "end": 1}
            )
            self.assertIn("…[+", single)
            self.assertLess(len(single), 2300)
            self.assertNotIn("x" * 5000, single)

            _, page = self._call(
                client, "read_file", {"path": "many_long.txt", "start": 1, "end": 400}
            )
            self.assertLessEqual(len(page.encode("utf-8")), 65536)
            self.assertIn("output byte cap reached", page)

            _, found = self._call(
                client,
                "search_text",
                {"query": "UNIQUE_OVERSIZED_MARKER", "path": ".", "max_results": 5},
                timeout=10,
            )
            self.assertEqual(found, "no matches")
        finally:
            client.close()

    def test_search_text_rejects_unsafe_regex_and_times_out(self) -> None:
        """应修 #2：嵌套量词/超长查询直接拒绝；绕过启发式的回溯由子进程超时终止。"""
        (self.workspace / "redos.txt").write_text(
            "a" * 40 + "b\n", encoding="utf-8"
        )
        client = self._spawn()
        try:
            for query, expected in (
                ("(a+)+$", "nested quantifiers"),
                ("(a*)*", "nested quantifiers"),
                ("(a+)+", "nested quantifiers"),
                ("a" * 201, "exceeds 200 characters"),
            ):
                started = time.monotonic()
                _, body = self._call(
                    client,
                    "search_text",
                    {"query": query, "path": ".", "max_results": 5},
                    timeout=10,
                )
                elapsed = time.monotonic() - started
                self.assertTrue(body.startswith("ERROR:"), body)
                self.assertIn(expected, body)
                self.assertLess(elapsed, 3.0)

            started = time.monotonic()
            _, body = self._call(
                client,
                "search_text",
                {"query": "(a|aa)+$", "path": ".", "max_results": 5},
                timeout=10,
            )
            elapsed = time.monotonic() - started
            self.assertIn("ERROR: search timed out", body)
            self.assertLess(elapsed, 8.0)

            # 搜索子进程被终止后，server 事件循环仍应能立即响应其他工具。
            _, listing = self._call(client, "list_files", {"path": "src"}, timeout=5)
            self.assertEqual(listing, "src/hello.txt")
        finally:
            client.close()

    def test_output_cap_policy_is_consumed_at_runtime(self) -> None:
        """策略 output_cap 不是装饰文本：修改临时策略后 server 输出上限随策略变化。"""
        policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        policy["tools"]["read_file"]["output_cap"] = {
            "max_lines": 2,
            "max_line_bytes": 32,
            "max_bytes": 256,
        }
        with tempfile.TemporaryDirectory() as tmp:
            custom_policy = Path(tmp) / "policy.json"
            custom_policy.write_text(json.dumps(policy), encoding="utf-8")
            client = self._spawn(policy=custom_policy)
            try:
                _, page = self._call(
                    client,
                    "read_file",
                    {"path": "big.txt", "start": 1, "end": 400},
                )
                lines = page.split("\n")
                self.assertEqual(len(lines), 2)
                self.assertTrue(lines[0].endswith("line 0"), lines[0])
            finally:
                client.close()

    @staticmethod
    def _child_pids(parent_pid: int) -> list[int]:
        """列出直接子进程 PID；用于 S1 孤儿看门狗回归测试。"""
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid="],
            capture_output=True,
            text=True,
            check=False,
        )
        children: list[int] = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and int(parts[1]) == parent_pid:
                children.append(int(parts[0]))
        return children

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """判断 PID 是否仍存活（僵尸进程不算存活）。"""
        result = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        state = result.stdout.strip()
        return bool(state) and not state.startswith("Z")

    def test_search_skips_configured_directories(self) -> None:
        """S2：策略 skip_dirs 中的依赖/缓存/构建目录不参与搜索。"""
        for dirname in ("node_modules", ".venv", "__pycache__", "dist", ".git"):
            directory = self.workspace / dirname
            directory.mkdir(exist_ok=True)
            (directory / "hidden.txt").write_text(
                "SKIPDIR_NEEDLE\n", encoding="utf-8"
            )
        (self.workspace / "visible.txt").write_text(
            "SKIPDIR_NEEDLE\n", encoding="utf-8"
        )
        client = self._spawn()
        try:
            _, found = self._call(
                client,
                "search_text",
                {"query": "SKIPDIR_NEEDLE", "path": ".", "max_results": 10},
            )
            self.assertEqual(found, "visible.txt:1:SKIPDIR_NEEDLE")
        finally:
            client.close()

    def test_search_full_repo_without_match_finishes_below_timeout(self) -> None:
        """S2：对本仓全树（含 node_modules/.venv）无匹配搜索应在超时预算内完成。"""
        client = StdioMcpClient(
            [
                sys.executable,
                str(SERVER_SCRIPT),
                "--policy",
                str(POLICY_PATH),
                "--workspace",
                str(REPO_ROOT),
            ]
        )
        try:
            self.assertIn("result", client.initialize())
            query = "__no_such_" + "token_7f3a__"
            started = time.monotonic()
            _, found = self._call(
                client,
                "search_text",
                {"query": query, "path": ".", "max_results": 5},
                timeout=10,
            )
            elapsed = time.monotonic() - started
            self.assertEqual(found, "no matches")
            self.assertLess(elapsed, 4.5)
        finally:
            client.close()

    def test_read_and_search_reject_binary_and_non_utf8(self) -> None:
        """S3：.pyc/NUL 与 latin-1 非 UTF-8 文件应被拒绝/跳过，多字节截断不产生 U+FFFD。"""
        (self.workspace / "tiny.pyc").write_bytes(
            b"\x00\x01needle_in_pyc\xff\xfe"
        )
        (self.workspace / "latin.txt").write_bytes(
            b"caf\xe9 needle_latinx\n"
        )
        (self.workspace / "multibyte.txt").write_text(
            "中" * 1000 + "\n", encoding="utf-8"
        )
        client = self._spawn()
        try:
            _, pyc = self._call(client, "read_file", {"path": "tiny.pyc"})
            self.assertTrue(pyc.startswith("ERROR:"), pyc)
            self.assertIn("binary file", pyc)
            self.assertNotIn("needle_in_pyc", pyc)

            _, latin = self._call(client, "read_file", {"path": "latin.txt"})
            self.assertTrue(latin.startswith("ERROR:"), latin)
            self.assertIn("UnicodeDecodeError", latin)

            _, multibyte = self._call(
                client,
                "read_file",
                {"path": "multibyte.txt", "start": 1, "end": 1},
            )
            self.assertIn("…[+1002 bytes]", multibyte)
            self.assertNotIn("\ufffd", multibyte)

            _, found_pyc = self._call(
                client,
                "search_text",
                {"query": "needle_in_pyc", "path": ".", "max_results": 5},
            )
            self.assertEqual(found_pyc, "no matches")
            _, found_latin = self._call(
                client,
                "search_text",
                {"query": "needle_latinx", "path": ".", "max_results": 5},
            )
            self.assertEqual(found_latin, "no matches")
        finally:
            client.close()

    def test_read_file_crlf_trailing_newline_and_range_scoped_binary(self) -> None:
        """N1：CRLF 去掉 CR、末尾换行不产生幻影空行，end 之后的 NUL 不影响本次读取。"""
        (self.workspace / "crlf.txt").write_bytes(b"line1\r\nline2\r\n")
        (self.workspace / "nul_after_range.txt").write_bytes(
            b"a\nb\nc\nd\nneedle\x00tail\n"
        )
        client = self._spawn()
        try:
            _, second = self._call(
                client, "read_file", {"path": "crlf.txt", "start": 2, "end": 2}
            )
            self.assertEqual(second, "    2  line2")
            _, all_lines = self._call(
                client, "read_file", {"path": "crlf.txt", "start": 1, "end": 400}
            )
            self.assertEqual(all_lines, "    1  line1\n    2  line2")
            _, beyond = self._call(
                client, "read_file", {"path": "crlf.txt", "start": 3, "end": 3}
            )
            self.assertTrue(beyond.startswith("ERROR:"), beyond)
            self.assertIn("beyond 2 lines", beyond)
            is_error, scoped = self._call(
                client,
                "read_file",
                {"path": "nul_after_range.txt", "start": 1, "end": 3},
            )
            self.assertFalse(is_error, scoped)
            self.assertEqual(scoped, "    1  a\n    2  b\n    3  c")
        finally:
            client.close()

    def test_list_files_prunes_skip_dirs_only_below_explicit_base(self) -> None:
        """N2：遍历时按 skip_dirs 剪枝；显式路径进入被跳过目录仍正常列出与搜索。"""
        for dirname in ("node_modules", ".venv", "__pycache__", "dist", ".git"):
            directory = self.workspace / dirname
            directory.mkdir(exist_ok=True)
            (directory / "hidden.txt").write_text(
                "SKIPDIR_NEEDLE\n", encoding="utf-8"
            )
        (self.workspace / "visible.txt").write_text(
            "SKIPDIR_NEEDLE\n", encoding="utf-8"
        )
        client = self._spawn()
        try:
            _, implicit = self._call(
                client, "list_files", {"path": ".", "glob": "**/hidden.txt"}
            )
            self.assertEqual(implicit, "no files")
            _, visible = self._call(
                client, "list_files", {"path": ".", "glob": "visible.txt"}
            )
            self.assertEqual(visible, "visible.txt")
            _, explicit = self._call(
                client, "list_files", {"path": "node_modules", "glob": "*"}
            )
            self.assertEqual(explicit, "node_modules/hidden.txt")
            _, explicit_search = self._call(
                client,
                "search_text",
                {"query": "SKIPDIR_NEEDLE", "path": "node_modules", "max_results": 10},
            )
            self.assertEqual(
                explicit_search, "node_modules/hidden.txt:1:SKIPDIR_NEEDLE"
            )
        finally:
            client.close()

    def test_search_multibyte_truncation_and_nul_only_utf8_skip(self) -> None:
        """N3：搜索行按字符边界截断；合法 UTF-8 中含 NUL 的文件仍按二进制跳过。"""
        (self.workspace / "cjk_search.txt").write_text(
            "中" * 100 + "\n", encoding="utf-8"
        )
        (self.workspace / "nul_valid.txt").write_bytes(
            b"needle_in_nul\x00tail\n"
        )
        client = self._spawn()
        try:
            _, found = self._call(
                client,
                "search_text",
                {"query": "中", "path": ".", "max_results": 5},
            )
            rows = [
                row
                for row in found.split("\n")
                if row.startswith("cjk_search.txt:1:")
            ]
            self.assertEqual(len(rows), 1, found)
            cut = rows[0].split(":", 2)[2]
            self.assertEqual(cut, "中" * 53)
            self.assertNotIn("\ufffd", cut)
            self.assertLessEqual(len(cut.encode("utf-8")), 160)
            _, skipped = self._call(
                client,
                "search_text",
                {"query": "needle_in_nul", "path": ".", "max_results": 5},
            )
            self.assertEqual(skipped, "no matches")
        finally:
            client.close()

    def test_search_worker_watchdog_enforces_time_budget(self) -> None:
        """N3/M25：父进程存活时，超过 timeout_seconds 预算的 worker 仍须自杀退出。"""
        directory = self.workspace / "budget"
        directory.mkdir()
        (directory / "redos.txt").write_text("a" * 40 + "b\n", encoding="utf-8")
        payload = json.dumps(
            {
                "root": str(self.workspace.resolve()),
                "base": str(directory.resolve()),
                "query": "(a|aa)+$",
                "max_results": 5,
                "max_line_bytes": 160,
                "max_file_bytes": 2_000_000,
                "skip_dirs": [],
                "parent_pid": os.getpid(),
                "timeout_seconds": 0.1,
            }
        )
        worker = subprocess.Popen(
            [sys.executable, str(PYTHON_DIR / "search_worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        started = time.monotonic()
        try:
            worker.communicate(payload, timeout=4)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.communicate()
            self.fail("search worker watchdog did not enforce the time budget")
        elapsed = time.monotonic() - started
        self.assertNotEqual(worker.returncode, 0)
        self.assertLess(elapsed, 3.5)

    def test_search_worker_exits_when_server_is_killed(self) -> None:
        """S1：ReDoS 搜索进行中 SIGKILL server，worker 看门狗须在 3 秒内自杀不留孤儿。"""
        (self.workspace / "redos.txt").write_text(
            "a" * 40 + "b\n", encoding="utf-8"
        )
        client = self._spawn()
        child_pids: list[int] = []
        try:
            assert client.proc.stdin is not None
            client.proc.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 999,
                        "method": "tools/call",
                        "params": {
                            "name": "search_text",
                            "arguments": {
                                "query": "(a|aa)+$",
                                "path": ".",
                                "max_results": 5,
                            },
                        },
                    }
                )
                + "\n"
            )
            client.proc.stdin.flush()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not child_pids:
                child_pids = self._child_pids(client.proc.pid)
                if not child_pids:
                    time.sleep(0.05)
            self.assertTrue(child_pids, "search worker child process did not start")
            time.sleep(0.3)  # 让 worker 进入回溯并把看门狗装好
            client.proc.kill()
            client.proc.wait(timeout=5)
            deadline = time.monotonic() + 3.0
            alive = [pid for pid in child_pids if self._pid_alive(pid)]
            while alive and time.monotonic() < deadline:
                time.sleep(0.05)
                alive = [pid for pid in child_pids if self._pid_alive(pid)]
            self.assertEqual(alive, [], f"orphan search worker still alive: {alive}")
        finally:
            for pid in child_pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    continue
            if client.proc.poll() is None:
                client.proc.kill()
                client.proc.wait(timeout=5)
            for stream in (
                client.proc.stdin,
                client.proc.stdout,
                client.proc.stderr,
            ):
                if stream is not None:
                    stream.close()


if __name__ == "__main__":
    unittest.main()
