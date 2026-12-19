#!/usr/bin/env python3
"""End-to-end stdio JSON-RPC integration tests for the Python MCP server."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parent.parent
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

    def request(self, method: str, params: dict | None = None) -> dict:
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


if __name__ == "__main__":
    unittest.main()
