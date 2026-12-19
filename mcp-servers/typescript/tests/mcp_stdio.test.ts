import assert from "node:assert/strict";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import {
  mkdirSync,
  mkdtempSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const SERVER_PATH = resolve(HERE, "..", "server.ts");
const POLICY_PATH = resolve(HERE, "..", "..", "mcp-tool-policy.json");

interface JsonRpcMessage {
  id?: number;
  result?: {
    tools?: Array<{ name: string }>;
    content?: Array<{ type: string; text: string }>;
    isError?: boolean;
  };
  error?: { code: number; message: string };
}

class StdioClient {
  private readonly proc: ChildProcessWithoutNullStreams;
  private readonly pending = new Map<number, (msg: JsonRpcMessage) => void>();
  private nextId = 1;

  constructor(args: string[]) {
    this.proc = spawn(process.execPath, [SERVER_PATH, ...args], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    const rl = createInterface({ input: this.proc.stdout });
    rl.on("line", (line) => {
      if (!line.trim()) return;
      const msg = JSON.parse(line) as JsonRpcMessage;
      if (msg.id !== undefined) {
        const resolver = this.pending.get(msg.id);
        if (resolver) {
          this.pending.delete(msg.id);
          resolver(msg);
        }
      }
    });
  }

  request(method: string, params?: Record<string, unknown>): Promise<JsonRpcMessage> {
    const id = this.nextId;
    this.nextId += 1;
    return new Promise((resolvePromise, rejectPromise) => {
      const timer = setTimeout(
        () => rejectPromise(new Error(`timeout waiting for ${method}`)),
        5000,
      );
      this.pending.set(id, (msg) => {
        clearTimeout(timer);
        resolvePromise(msg);
      });
      const payload =
        params === undefined
          ? { jsonrpc: "2.0", id, method }
          : { jsonrpc: "2.0", id, method, params };
      this.proc.stdin.write(`${JSON.stringify(payload)}\n`);
    });
  }

  notify(method: string, params?: Record<string, unknown>): void {
    const payload =
      params === undefined
        ? { jsonrpc: "2.0", method }
        : { jsonrpc: "2.0", method, params };
    this.proc.stdin.write(`${JSON.stringify(payload)}\n`);
  }

  async initialize(): Promise<JsonRpcMessage> {
    const resp = await this.request("initialize", {
      protocolVersion: "2024-11-05",
      capabilities: {},
      clientInfo: { name: "ts-verify-client", version: "0.1.0" },
    });
    this.notify("notifications/initialized", {});
    return resp;
  }

  close(): void {
    this.proc.stdin.end();
    this.proc.kill("SIGTERM");
  }
}

describe("TypeScript MCP server stdio roundtrip", () => {
  it("serves read tools, blocks escapes and unapproved writes, and rate-limits approved writes", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-ws-"));
    const outsideDir = mkdtempSync(join(tmpdir(), "agk-ts-out-"));
    const outsideFile = join(outsideDir, "secret.txt");
    mkdirSync(join(workspace, "src"));
    writeFileSync(
      join(workspace, "src", "hello.txt"),
      "alpha\nbeta needle\ngamma\n",
      "utf8",
    );
    writeFileSync(outsideFile, "top-secret\n", "utf8");
    symlinkSync(outsideFile, join(workspace, "escape_link.txt"));

    const readClient = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    const writeClient = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
      "--approved",
      "run_sql",
    ]);

    try {
      const initResp = await readClient.initialize();
      assert.ok(initResp.result !== undefined);

      const listed = await readClient.request("tools/list", {});
      const names = (listed.result?.tools ?? []).map((t) => t.name).sort();
      assert.deepEqual(names, [
        "list_files",
        "read_file",
        "run_sql",
        "search_text",
      ]);

      const filesResp = await readClient.request("tools/call", {
        name: "list_files",
        arguments: { path: "." },
      });
      const filesText = filesResp.result?.content?.[0]?.text ?? "";
      assert.equal(Boolean(filesResp.result?.isError), false);
      assert.ok(filesText.includes("src/hello.txt"));
      assert.equal(filesText.includes("escape_link.txt"), false);

      const readResp = await readClient.request("tools/call", {
        name: "read_file",
        arguments: { path: "src/hello.txt", start: 1, end: 2 },
      });
      assert.equal(Boolean(readResp.result?.isError), false);
      assert.ok((readResp.result?.content?.[0]?.text ?? "").includes("beta needle"));

      const searchResp = await readClient.request("tools/call", {
        name: "search_text",
        arguments: { query: "needle", path: "src" },
      });
      assert.equal(Boolean(searchResp.result?.isError), false);
      assert.ok(
        (searchResp.result?.content?.[0]?.text ?? "").includes(
          "src/hello.txt:2:beta needle",
        ),
      );

      const escapeResp = await readClient.request("tools/call", {
        name: "read_file",
        arguments: { path: "../etc/passwd" },
      });
      assert.equal(escapeResp.result?.isError, true);
      assert.ok((escapeResp.result?.content?.[0]?.text ?? "").includes("DENIED"));

      const symlinkResp = await readClient.request("tools/call", {
        name: "read_file",
        arguments: { path: "escape_link.txt" },
      });
      assert.equal(symlinkResp.result?.isError, true);
      assert.ok((symlinkResp.result?.content?.[0]?.text ?? "").includes("DENIED"));

      const unapprovedSql = await readClient.request("tools/call", {
        name: "run_sql",
        arguments: { sql: "SELECT 1" },
      });
      assert.equal(unapprovedSql.result?.isError, true);
      assert.ok(
        (unapprovedSql.result?.content?.[0]?.text ?? "").includes(
          "needs human approval",
        ),
      );

      await writeClient.initialize();
      for (let i = 0; i < 5; i += 1) {
        const okSql = await writeClient.request("tools/call", {
          name: "run_sql",
          arguments: { sql: `SELECT ${i}` },
        });
        assert.equal(Boolean(okSql.result?.isError), false);
        assert.ok(
          (okSql.result?.content?.[0]?.text ?? "").includes(
            `EXECUTED (approved): SELECT ${i}`,
          ),
        );
      }

      const throttled = await writeClient.request("tools/call", {
        name: "run_sql",
        arguments: { sql: "SELECT 6" },
      });
      assert.equal(throttled.result?.isError, true);
      assert.ok(
        (throttled.result?.content?.[0]?.text ?? "").includes(
          "rate limit exceeded",
        ),
      );
    } finally {
      readClient.close();
      writeClient.close();
      rmSync(workspace, { recursive: true, force: true });
      rmSync(outsideDir, { recursive: true, force: true });
    }
  });
});
