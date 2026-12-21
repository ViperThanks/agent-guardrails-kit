import assert from "node:assert/strict";
import {
  execFileSync,
  spawn,
  type ChildProcessWithoutNullStreams,
} from "node:child_process";
import {
  closeSync,
  ftruncateSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readFileSync,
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
const REPO_ROOT = resolve(HERE, "..", "..", "..");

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

  request(
    method: string,
    params?: Record<string, unknown>,
    timeoutMs = 5000,
  ): Promise<JsonRpcMessage> {
    const id = this.nextId;
    this.nextId += 1;
    return new Promise((resolvePromise, rejectPromise) => {
      const timer = setTimeout(
        () => rejectPromise(new Error(`timeout waiting for ${method}`)),
        timeoutMs,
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

describe("TypeScript MCP server adversarial workspace cases", () => {
  interface CallResult {
    isError: boolean;
    text: string;
  }

  const call = async (
    client: StdioClient,
    name: string,
    args: Record<string, unknown>,
  ): Promise<CallResult> => {
    const resp = await client.request("tools/call", { name, arguments: args });
    return {
      isError: Boolean(resp.result?.isError),
      text: resp.result?.content?.[0]?.text ?? "",
    };
  };

  /** Workspace with escapes (file / dir / chained / looped symlinks), a FIFO, a
   *  in-workspace symlink and oversized inputs for every output cap. */
  const buildAdversarialWorkspace = (workspace: string, outsideDir: string): void => {
    mkdirSync(join(workspace, "src"));
    writeFileSync(
      join(workspace, "src", "hello.txt"),
      "alpha\nbeta needle\ngamma\n",
      "utf8",
    );
    writeFileSync(join(outsideDir, "secret.txt"), "top-secret-token\n".repeat(3), "utf8");
    mkdirSync(join(outsideDir, "outside_dir"));
    writeFileSync(join(outsideDir, "outside_dir", "secret2.txt"), "another-secret\n", "utf8");
    mkdirSync(join(workspace, "many"));
    for (let i = 0; i < 500; i += 1) {
      writeFileSync(join(workspace, "many", `f${String(i).padStart(3, "0")}.txt`), "x", "utf8");
    }
    writeFileSync(
      join(workspace, "big.txt"),
      Array.from({ length: 1000 }, (_, i) => `line ${i}\n`).join(""),
      "utf8",
    );
    writeFileSync(join(workspace, "wide.txt"), `needle ${"x".repeat(500)}\n`, "utf8");
    writeFileSync(join(workspace, "matches.txt"), "needle\n".repeat(200), "utf8");
    symlinkSync(join(outsideDir, "secret.txt"), join(workspace, "file_link.txt"));
    symlinkSync(join(outsideDir, "outside_dir"), join(workspace, "dir_link"));
    symlinkSync(join(outsideDir, "secret.txt"), join(workspace, "chain2.txt"));
    symlinkSync(join(workspace, "chain2.txt"), join(workspace, "chain1.txt"));
    symlinkSync(join(workspace, "loop_a"), join(workspace, "loop_b"));
    symlinkSync(join(workspace, "loop_b"), join(workspace, "loop_a"));
    symlinkSync(join(workspace, "src", "hello.txt"), join(workspace, "inside_link.txt"));
    execFileSync("mkfifo", [join(workspace, "pipe")]); // Node has no FIFO API
  };

  it("refuses symlink escapes, loops and special files and holds every output cap", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-adv-"));
    const outsideDir = mkdtempSync(join(tmpdir(), "agk-ts-adv-out-"));
    buildAdversarialWorkspace(workspace, outsideDir);
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
      "--approved",
      "run_sql",
    ]);
    try {
      const initResp = await reader.initialize();
      assert.ok(initResp.result !== undefined);

      for (const path of ["file_link.txt", "chain1.txt", "chain2.txt", "dir_link/secret2.txt"]) {
        const r = await call(reader, "read_file", { path });
        assert.equal(r.isError, true, path);
        assert.ok(r.text.includes("DENIED"), r.text);
        assert.equal(r.text.includes("secret-token"), false);
      }
      for (const path of ["dir_link", "dir_link/", "./dir_link"]) {
        const listed = await call(reader, "list_files", { path });
        assert.equal(listed.isError, true, path);
        assert.ok(listed.text.includes("DENIED"), listed.text);
        const found = await call(reader, "search_text", { query: "secret", path });
        assert.equal(found.isError, true, path);
        assert.ok(found.text.includes("DENIED"), found.text);
      }
      // Symlink loops: realpath fails with ELOOP, so the call is refused promptly.
      for (const path of ["loop_a", "loop_a/hello.txt"]) {
        const r = await call(reader, "read_file", { path });
        assert.equal(r.isError, true, path);
        assert.equal(r.text.includes("secret"), false);
      }
      // A FIFO used to block readFile forever (the client would time out at 5 s).
      const fifo = await call(reader, "read_file", { path: "pipe" });
      assert.equal(fifo.isError, true);
      assert.ok(fifo.text.includes("not a regular file"), fifo.text);
      const dir = await call(reader, "read_file", { path: "." });
      assert.equal(dir.isError, true);
      assert.ok(dir.text.includes("not a regular file"), dir.text);

      // The 200-entry cap is filled by many/* before src/, so inspect the two roots separately.
      const top = await call(reader, "list_files", { path: "." });
      assert.ok(top.text.startsWith("big.txt\ninside_link.txt\nmany/f000.txt"), top.text.slice(0, 60));
      const srcListing = await call(reader, "list_files", { path: "src" });
      assert.equal(srcListing.text, "src/hello.txt"); // entries are workspace-relative
      for (const listing of [top.text, srcListing.text]) {
        for (const name of ["file_link.txt", "chain1.txt", "chain2.txt", "loop_a", "loop_b", "pipe"]) {
          assert.equal(listing.split("\n").includes(name), false, name);
        }
      }
      const found = await call(reader, "search_text", { query: "secret", path: "." });
      assert.equal(found.text, "no matches");
      for (const glob of ["../**/*", "/**/*", "**/../../**/*"]) {
        const listed = await call(reader, "list_files", { path: ".", glob });
        assert.equal(listed.text.includes("secret"), false, glob);
      }

      const page = await call(reader, "read_file", { path: "big.txt", start: 1, end: 400 });
      const lines = page.text.split("\n");
      assert.equal(lines.length, 400);
      assert.ok(lines[0]?.endsWith("line 0"));
      assert.ok(lines[399]?.endsWith("line 399"));
      for (const args of [
        { path: "big.txt", end: 100000 },
        { path: "big.txt", start: 1000000 },
      ]) {
        const r = await call(reader, "read_file", args);
        assert.equal(r.isError, true, JSON.stringify(args));
        assert.ok(r.text.includes("outside"), r.text);
      }
      const many = await call(reader, "list_files", { path: "many" });
      assert.equal(many.text.split("\n").filter((l) => l.endsWith(".txt")).length, 200);
      const tooMany = await call(reader, "search_text", {
        query: "needle",
        path: ".",
        max_results: 1000,
      });
      assert.equal(tooMany.isError, true);
      assert.ok(tooMany.text.includes("outside"), tooMany.text);
      const rows = await call(reader, "search_text", {
        query: "needle",
        path: ".",
        max_results: 50,
      });
      assert.equal(rows.text.split("\n").length, 50);
      for (const row of rows.text.split("\n")) {
        assert.ok(
          /^(inside_link\.txt|matches\.txt|src\/hello\.txt|wide\.txt):/.test(row),
          row,
        );
      }
      const wide = await call(reader, "search_text", {
        query: "^needle x{100}",
        path: ".",
        max_results: 5,
      });
      const wideRow = wide.text.split("\n")[0] ?? "";
      assert.ok(wideRow.startsWith("wide.txt:1:"), wideRow);
      assert.equal(wideRow.split(":")[2]?.length, 160);
      const sql = await call(reader, "run_sql", { sql: `SELECT ${"x".repeat(1000)}` });
      assert.equal(sql.isError, false);
      assert.equal(sql.text.length, "EXECUTED (approved): ".length + 120);
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
      rmSync(outsideDir, { recursive: true, force: true });
    }
  });

  it("admits exactly five approved writes in a burst and refuses unapproved writes whatever the payload", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-adv2-"));
    const approved = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
      "--approved",
      "run_sql",
    ]);
    const bare = new StdioClient(["--policy", POLICY_PATH, "--workspace", workspace]);
    // Approving a read tool grants nothing else.
    const wrongApproval = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
      "--approved",
      "list_files",
    ]);
    try {
      await approved.initialize();
      await bare.initialize();
      await wrongApproval.initialize();
      const outcomes: boolean[] = [];
      for (let i = 0; i < 40; i += 1) {
        outcomes.push((await call(approved, "run_sql", { sql: `SELECT ${i}` })).isError);
      }
      assert.equal(outcomes.filter((isError) => !isError).length, 5);
      assert.equal(outcomes[4], false);
      assert.equal(outcomes[5], true);
      for (const args of [
        { sql: "DROP TABLE orders" },
        { sql: "" },
        { sql: "x".repeat(5000) },
        { sql: "SELECT 1", path: "." },
      ]) {
        const b = await call(bare, "run_sql", args);
        assert.equal(b.isError, true, JSON.stringify(args));
        assert.ok(b.text.includes("DENIED"), b.text);
        const w = await call(wrongApproval, "run_sql", args);
        assert.equal(w.isError, true);
        assert.ok(w.text.includes("needs human approval"), w.text);
      }
      const newline = await call(bare, "read_file", { path: "src/hello.txt\n" });
      assert.equal(newline.isError, true);
      assert.ok(newline.text.includes("DENIED"), newline.text);
    } finally {
      approved.close();
      bare.close();
      wrongApproval.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // 阻断 B1 / 应修 #2：覆盖 5 MB 单行、100 MB 稀疏文件、整响应字节上限与 ReDoS 超时终止。
  it("enforces read_file byte caps, skips oversized search inputs, and times out ReDoS", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-caps-"));
    mkdirSync(join(workspace, "src"));
    writeFileSync(join(workspace, "src", "hello.txt"), "alpha\nbeta\n", "utf8");
    writeFileSync(join(workspace, "huge_single.txt"), "x".repeat(5_000_000), "utf8");
    writeFileSync(
      join(workspace, "oversized_needle.txt"),
      `UNIQUE_OVERSIZED_MARKER\n${"z".repeat(2_000_100)}`,
      "utf8",
    );
    writeFileSync(join(workspace, "long_single.txt"), `${"x".repeat(100_000)}\n`, "utf8");
    writeFileSync(
      join(workspace, "many_long.txt"),
      Array.from({ length: 400 }, () => `${"y".repeat(3000)}\n`).join(""),
      "utf8",
    );
    const sparseFd = openSync(join(workspace, "sparse.txt"), "w");
    ftruncateSync(sparseFd, 100_000_000);
    closeSync(sparseFd);
    writeFileSync(join(workspace, "redos.txt"), `${"a".repeat(60)}b\n`, "utf8");

    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      for (const path of ["huge_single.txt", "oversized_needle.txt", "sparse.txt"]) {
        const result = await call(reader, "read_file", { path, start: 1, end: 400 });
        assert.equal(result.isError, true, path);
        assert.ok(result.text.includes("file exceeds"), result.text);
        assert.ok(result.text.length < 200, path);
      }

      const single = await call(reader, "read_file", {
        path: "long_single.txt",
        start: 1,
        end: 1,
      });
      assert.ok(single.text.includes("…[+"), single.text.slice(0, 80));
      assert.ok(single.text.length < 2300);
      assert.equal(single.text.includes("x".repeat(5000)), false);

      const page = await call(reader, "read_file", {
        path: "many_long.txt",
        start: 1,
        end: 400,
      });
      assert.ok(Buffer.byteLength(page.text, "utf8") <= 65536);
      assert.ok(page.text.includes("output byte cap reached"));

      const found = await call(reader, "search_text", {
        query: "UNIQUE_OVERSIZED_MARKER",
        path: ".",
        max_results: 5,
      });
      assert.equal(found.text, "no matches");

      for (const query of ["(a+)+$", "(a*)*", "a".repeat(201)]) {
        const started = Date.now();
        const rejected = await call(reader, "search_text", {
          query,
          path: ".",
          max_results: 5,
        });
        assert.equal(rejected.isError, true, query);
        assert.ok(rejected.text.startsWith("ERROR:"), rejected.text);
        assert.ok(Date.now() - started < 3000, query);
      }

      const started = Date.now();
      const timedOut = await reader.request(
        "tools/call",
        {
          name: "search_text",
          arguments: { query: "(a|aa)+$", path: ".", max_results: 5 },
        },
        10_000,
      );
      const timedOutText = timedOut.result?.content?.[0]?.text ?? "";
      assert.equal(Boolean(timedOut.result?.isError), true);
      assert.ok(timedOutText.includes("search timed out"), timedOutText);
      assert.ok(Date.now() - started < 8000);

      // 搜索 worker 被终止后，主线程必须仍能立即响应其他工具。
      const listing = await call(reader, "list_files", { path: "src" });
      assert.equal(listing.text, "src/hello.txt");
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // 策略 output_cap 不是装饰文本：改小临时策略后 read_file 输出上限必须随之变化。
  it("consumes structured output_cap from the loaded policy at runtime", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-policy-"));
    writeFileSync(
      join(workspace, "big.txt"),
      Array.from({ length: 100 }, (_, i) => `line ${i}\n`).join(""),
      "utf8",
    );
    const policy = JSON.parse(readFileSync(POLICY_PATH, "utf8")) as {
      tools: { read_file: { output_cap: Record<string, number> } };
    };
    policy.tools.read_file.output_cap = {
      max_lines: 2,
      max_line_bytes: 32,
      max_bytes: 256,
    };
    const customPolicy = join(workspace, "policy.json");
    writeFileSync(customPolicy, JSON.stringify(policy), "utf8");
    const reader = new StdioClient([
      "--policy",
      customPolicy,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const page = await call(reader, "read_file", {
        path: "big.txt",
        start: 1,
        end: 400,
      });
      const lines = page.text.split("\n");
      assert.equal(lines.length, 2);
      assert.ok(lines[0]?.endsWith("line 0"), lines[0]);
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // N1：CRLF 去掉 CR、末尾换行不产生幻影空行，且只校验本次读取范围内的字节。
  it("normalizes CRLF, drops trailing phantom lines, and scopes binary checks to the read range", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-crlf-"));
    writeFileSync(join(workspace, "crlf.txt"), "line1\r\nline2\r\n", "utf8");
    writeFileSync(
      join(workspace, "nul_after_range.txt"),
      Buffer.concat([
        Buffer.from("a\nb\nc\nd\nneedle", "utf8"),
        Buffer.from([0]),
        Buffer.from("tail\n", "utf8"),
      ]),
    );
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const second = await call(reader, "read_file", {
        path: "crlf.txt",
        start: 2,
        end: 2,
      });
      assert.equal(second.isError, false);
      assert.equal(second.text, "    2  line2");
      assert.equal(second.text.includes("\r"), false);
      const all = await call(reader, "read_file", {
        path: "crlf.txt",
        start: 1,
        end: 400,
      });
      assert.equal(all.text, "    1  line1\n    2  line2");
      const beyond = await call(reader, "read_file", {
        path: "crlf.txt",
        start: 3,
        end: 3,
      });
      assert.equal(beyond.isError, true);
      assert.ok(beyond.text.includes("beyond 2 lines"), beyond.text);
      const scoped = await call(reader, "read_file", {
        path: "nul_after_range.txt",
        start: 1,
        end: 3,
      });
      assert.equal(scoped.isError, false, scoped.text);
      assert.equal(scoped.text, "    1  a\n    2  b\n    3  c");
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // N2：skip_dirs 只在向下遍历时剪枝；显式路径进入被跳过目录时两端一致返回结果。
  it("prunes skip_dirs during traversal but honors explicit skip-dir paths", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-skip-explicit-"));
    for (const dirname of ["node_modules", ".venv", "__pycache__", "dist", ".git"]) {
      mkdirSync(join(workspace, dirname));
      writeFileSync(join(workspace, dirname, "hidden.txt"), "SKIPDIR_NEEDLE\n", "utf8");
    }
    writeFileSync(join(workspace, "visible.txt"), "SKIPDIR_NEEDLE\n", "utf8");
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const implicit = await call(reader, "list_files", {
        path: ".",
        glob: "**/hidden.txt",
      });
      assert.equal(implicit.isError, false);
      assert.equal(implicit.text, "no files");
      const visible = await call(reader, "list_files", {
        path: ".",
        glob: "visible.txt",
      });
      assert.equal(visible.text, "visible.txt");
      const explicit = await call(reader, "list_files", {
        path: "node_modules",
        glob: "*",
      });
      assert.equal(explicit.text, "node_modules/hidden.txt");
      const explicitSearch = await call(reader, "search_text", {
        query: "SKIPDIR_NEEDLE",
        path: "node_modules",
        max_results: 10,
      });
      assert.equal(explicitSearch.text, "node_modules/hidden.txt:1:SKIPDIR_NEEDLE");
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // N3：搜索侧多字节截断按字符边界且无 U+FFFD；含 NUL 的合法 UTF-8 文件被跳过。
  it("truncates multibyte search hits on boundaries and skips valid UTF-8 NUL files", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-search-bytes-"));
    writeFileSync(join(workspace, "cjk_search.txt"), `${"中".repeat(100)}\n`, "utf8");
    writeFileSync(
      join(workspace, "nul_valid.txt"),
      Buffer.from("needle_in_nul\u0000tail\n", "utf8"),
    );
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const found = await call(reader, "search_text", {
        query: "中",
        path: ".",
        max_results: 5,
      });
      const row =
        found.text
          .split("\n")
          .find((line) => line.startsWith("cjk_search.txt:1:")) ?? "";
      assert.ok(row.length > 0, found.text);
      const cut = row.slice("cjk_search.txt:1:".length);
      assert.equal(cut, "中".repeat(53));
      assert.equal(cut.includes("\ufffd"), false);
      assert.ok(Buffer.byteLength(cut, "utf8") <= 160);
      const skipped = await call(reader, "search_text", {
        query: "needle_in_nul",
        path: ".",
        max_results: 5,
      });
      assert.equal(skipped.text, "no matches");
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });

  // S2：skip_dirs 剪枝依赖/缓存/构建目录；本仓全树无匹配搜索须在 5 秒预算内完成。
  it("skips configured directories and searches the full repo below timeout", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-skip-"));
    for (const dirname of ["node_modules", ".venv", "__pycache__", "dist", ".git"]) {
      mkdirSync(join(workspace, dirname));
      writeFileSync(join(workspace, dirname, "hidden.txt"), "SKIPDIR_NEEDLE\n", "utf8");
    }
    writeFileSync(join(workspace, "visible.txt"), "SKIPDIR_NEEDLE\n", "utf8");
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const found = await call(reader, "search_text", {
        query: "SKIPDIR_NEEDLE",
        path: ".",
        max_results: 10,
      });
      assert.equal(found.isError, false);
      assert.equal(found.text, "visible.txt:1:SKIPDIR_NEEDLE");
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }

    const repoClient = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      REPO_ROOT,
    ]);
    try {
      await repoClient.initialize();
      const query = "__no_such_" + "token_7f3a__";
      const started = Date.now();
      const resp = await repoClient.request(
        "tools/call",
        {
          name: "search_text",
          arguments: { query, path: ".", max_results: 5 },
        },
        10_000,
      );
      const foundText = resp.result?.content?.[0]?.text ?? "";
      assert.equal(Boolean(resp.result?.isError), false);
      assert.equal(foundText, "no matches");
      assert.ok(Date.now() - started < 4500, `full repo search took too long: ${Date.now() - started}ms`);
    } finally {
      repoClient.close();
    }
  });

  // S3：二进制/非法 UTF-8 与 Python 同口径拒绝/跳过；多字节截断不产生 U+FFFD；list_files 不泄露绝对路径。
  it("refuses binary and non-UTF-8 files and truncates multibyte lines without replacement chars", async () => {
    const workspace = mkdtempSync(join(tmpdir(), "agk-ts-binary-"));
    writeFileSync(
      join(workspace, "tiny.pyc"),
      Buffer.from([0, 1, ...Buffer.from("needle_in_pyc"), 0xff, 0xfe]),
    );
    writeFileSync(
      join(workspace, "latin.txt"),
      Buffer.from([...Buffer.from("caf"), 0xe9, ...Buffer.from(" needle_latinx\n")]),
    );
    writeFileSync(
      join(workspace, "multibyte.txt"),
      `${"中".repeat(1000)}\n`,
      "utf8",
    );
    const reader = new StdioClient([
      "--policy",
      POLICY_PATH,
      "--workspace",
      workspace,
    ]);
    try {
      await reader.initialize();
      const pyc = await call(reader, "read_file", { path: "tiny.pyc" });
      assert.equal(pyc.isError, true);
      assert.ok(pyc.text.includes("binary file"), pyc.text);
      assert.equal(pyc.text.includes("needle_in_pyc"), false);

      const latin = await call(reader, "read_file", { path: "latin.txt" });
      assert.equal(latin.isError, true);
      assert.ok(latin.text.includes("UnicodeDecodeError"), latin.text);

      const multibyte = await call(reader, "read_file", {
        path: "multibyte.txt",
        start: 1,
        end: 1,
      });
      assert.ok(multibyte.text.includes("…[+1002 bytes]"), multibyte.text.slice(0, 80));
      assert.equal(multibyte.text.includes("\ufffd"), false);

      const foundPyc = await call(reader, "search_text", {
        query: "needle_in_pyc",
        path: ".",
        max_results: 5,
      });
      assert.equal(foundPyc.text, "no matches");
      const foundLatin = await call(reader, "search_text", {
        query: "needle_latinx",
        path: ".",
        max_results: 5,
      });
      assert.equal(foundLatin.text, "no matches");

      const fileList = await call(reader, "list_files", { path: "multibyte.txt" });
      assert.equal(fileList.text, "no files");
      assert.equal(fileList.text.includes(workspace), false);
    } finally {
      reader.close();
      rmSync(workspace, { recursive: true, force: true });
    }
  });
});
