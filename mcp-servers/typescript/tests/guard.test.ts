import assert from "node:assert/strict";
import { dirname, resolve } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { loadPolicy, pathOk, ToolGuard, withinLimits } from "../guard.ts";
import {
  hasNestedQuantifiers,
  MAX_QUERY_CHARS,
  validateSearchQuery,
} from "../regex_safety.ts";

const HERE = dirname(fileURLToPath(import.meta.url));
const POLICY_PATH = resolve(HERE, "..", "..", "mcp-tool-policy.json");

describe("ToolGuard (TypeScript)", () => {
  it("rejects allow-by-default policies", () => {
    assert.throws(
      () =>
        new ToolGuard({
          server: "bad",
          default_decision: "allow",
          tools: {
            read_file: {
              risk: "read",
              readOnlyHint: true,
              allowed_args: ["path"],
            },
          },
        }),
      /default_decision/,
    );
  });

  it("denies undeclared tools and unexpected arguments", () => {
    const guard = new ToolGuard(loadPolicy(POLICY_PATH));
    const unknown = guard.decide("format_disk", {});
    assert.ok(unknown !== null && unknown.includes("not in the policy"));

    const extra = guard.decide("read_file", {
      path: "src/app.ts",
      encoding: "utf8",
    });
    assert.ok(extra !== null && extra.includes("unexpected argument"));
  });

  it("confines paths to relative safe workspace segments", () => {
    assert.equal(pathOk("src/app.ts"), true);
    assert.equal(pathOk("src/sub/../app.ts"), true);
    assert.equal(pathOk("../secrets.env"), false);
    assert.equal(pathOk("/etc/passwd"), false);
    assert.equal(pathOk("~/.ssh/id_ed25519"), false);
    assert.equal(pathOk("a\\..\\b"), false);
    assert.equal(pathOk(""), false);
  });

  it("exposes structured output caps from the loaded policy", () => {
    // 策略 output_cap 必须是结构化对象，且能被 guard 提供给服务端实际消费。
    const guard = new ToolGuard(loadPolicy(POLICY_PATH));
    assert.deepEqual(guard.outputCap("read_file"), {
      max_lines: 400,
      max_line_bytes: 2000,
      max_bytes: 65536,
    });
    assert.deepEqual(guard.outputCap("run_sql"), { max_chars: 120 });
  });

  it("exposes skip_dirs from the loaded policy", () => {
    // 策略 skip_dirs 必须能被服务端读取用于搜索/列目录剪枝。
    const guard = new ToolGuard(loadPolicy(POLICY_PATH));
    assert.deepEqual(guard.skipDirs(), [
      ".git",
      "node_modules",
      ".venv",
      "__pycache__",
      "dist",
    ]);
  });

  it("rejects unsafe search queries before regex execution", () => {
    // 嵌套量词与超长查询必须在进入 RegExp 前拒绝，避免 ReDoS。
    for (const query of ["(a+)+$", "(a*)*", "((a)+)+", "(.*)*"]) {
      assert.equal(hasNestedQuantifiers(query), true, query);
      const reason = validateSearchQuery(query);
      assert.ok(reason !== null && reason.includes("nested quantifiers"), query);
    }
    assert.equal(hasNestedQuantifiers("needle"), false);
    assert.equal(validateSearchQuery("needle"), null);
    const tooLong = "a".repeat(MAX_QUERY_CHARS + 1);
    const reason = validateSearchQuery(tooLong);
    assert.ok(reason !== null && reason.includes("exceeds 200 characters"));
  });

  it("enforces numeric limits strictly on integers", () => {
    const guard = new ToolGuard(loadPolicy(POLICY_PATH));
    assert.equal(withinLimits(10, { min: 1, max: 50 }), true);
    assert.equal(withinLimits(1.5, { min: 1, max: 50 }), false);
    const high = guard.decide("search_text", { query: "x", max_results: 500 });
    assert.ok(high !== null && high.includes("outside"));
    const ok = guard.decide("search_text", { query: "x", max_results: 20 });
    assert.equal(ok, null);
  });

  it("requires explicit approval for write tools and enforces sliding-window rate limits", () => {
    let now = 1000;
    const policy = loadPolicy(POLICY_PATH);
    const unapproved = new ToolGuard(policy, new Set(), () => now);
    const denied = unapproved.decide("run_sql", { sql: "SELECT 1" });
    assert.ok(denied !== null && denied.includes("needs human approval"));

    const approved = new ToolGuard(policy, new Set(["run_sql"]), () => now);
    for (let i = 0; i < 5; i += 1) {
      assert.equal(approved.decide("run_sql", { sql: `SELECT ${i}` }), null);
    }
    const throttled = approved.decide("run_sql", { sql: "SELECT 6" });
    assert.ok(throttled !== null && throttled.includes("rate limit exceeded"));

    now += 61;
    assert.equal(approved.decide("run_sql", { sql: "SELECT 7" }), null);
  });
});

describe("ToolGuard adversarial parity cases (verified in a Linux clean-room container)", () => {
  const policy = loadPolicy(POLICY_PATH);

  it("rejects control characters, NUL and newline-terminated segments", () => {
    for (const bad of [
      "hello.txt\n",
      "src/hello.txt\n",
      "src\n/hello.txt",
      "src/he\nllo.txt",
      "src/hello.txt\r",
      "src/\thello.txt",
      "src/\0",
    ]) {
      assert.equal(pathOk(bad), false, JSON.stringify(bad));
    }
  });

  it("denies every traversal spelling but keeps in-workspace normalization", () => {
    const guard = new ToolGuard(policy);
    for (const bad of [
      "..",
      "../",
      "../x",
      "a/../../x",
      "a/b/../../../x",
      "./../x",
      "a/./.././../x",
      "/",
      "//x",
      "src//../..",
      "~user",
      "src/~x",
      "src\\..\\x",
    ]) {
      const reason = guard.decide("read_file", { path: bad });
      assert.ok(reason !== null && reason.includes("escapes the workspace"), bad);
    }
    for (const ok of [
      "src/sub/../app.ts",
      "./src/app.ts",
      "src/./app.ts",
      "a/b/../c/./d.txt",
      "dir with space/file name.txt",
      "src/",
    ]) {
      assert.equal(guard.decide("read_file", { path: ok }), null, ok);
    }
  });

  it("bounds every numeric argument that feeds an output cap", () => {
    const guard = new ToolGuard(policy);
    const cases: Array<[string, Record<string, unknown>]> = [
      ["read_file", { path: "a.txt", end: 401 }],
      ["read_file", { path: "a.txt", end: 1e9 }],
      ["read_file", { path: "a.txt", start: 0 }],
      ["read_file", { path: "a.txt", start: 100001 }],
      ["search_text", { query: "x", max_results: 51 }],
      ["search_text", { query: "x", max_results: 0 }],
    ];
    for (const [tool, args] of cases) {
      const reason = guard.decide(tool, args);
      assert.ok(reason !== null && reason.includes("outside"), `${tool} ${JSON.stringify(args)}`);
    }
  });

  it("admits exactly the per-minute budget under a burst and recovers after the window", () => {
    let now = 1000;
    const approved = new ToolGuard(policy, new Set(["run_sql"]), () => now);
    const burst = Array.from(
      { length: 50 },
      (_, i) => approved.decide("run_sql", { sql: `SELECT ${i}` }) === null,
    );
    assert.equal(burst.filter(Boolean).length, 5);
    assert.equal(burst[4], true);
    assert.equal(burst[5], false);
    assert.equal(burst[49], false);
    now += 61;
    const again = Array.from(
      { length: 7 },
      () => approved.decide("run_sql", { sql: "SELECT x" }) === null,
    );
    assert.deepEqual(again, [true, true, true, true, true, false, false]);
  });

  it("never lets rejected calls or wrong approvals widen the write tool", () => {
    let now = 1000;
    const approved = new ToolGuard(policy, new Set(["run_sql"]), () => now);
    for (let i = 0; i < 100; i += 1) {
      assert.notEqual(approved.decide("run_sql", { sql: "SELECT 1", extra: 1 }), null);
    }
    assert.equal(approved.decide("run_sql", { sql: "SELECT 1" }), null);
    const wrong = new ToolGuard(policy, new Set(["list_files", "RUN_SQL", "run_sql "]));
    for (const args of [
      { sql: "DROP TABLE orders" },
      { sql: "" },
      { sql: "SELECT 1", path: "a" },
      { path: "a" },
      {},
    ]) {
      assert.ok(wrong.decide("run_sql", args) !== null, JSON.stringify(args));
    }
    const denied = wrong.decide("run_sql", { sql: "SELECT 1" });
    assert.ok(denied !== null && denied.includes("needs human approval"));
  });
});
