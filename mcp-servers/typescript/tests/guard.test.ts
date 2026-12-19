import assert from "node:assert/strict";
import { dirname, resolve } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { loadPolicy, pathOk, ToolGuard, withinLimits } from "../guard.ts";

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
