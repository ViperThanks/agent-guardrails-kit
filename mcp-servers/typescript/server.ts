#!/usr/bin/env node
/**
 * Least-privilege MCP server (stdio transport) confined to one workspace.
 *
 * Every tool call is validated by ToolGuard against mcp-tool-policy.json
 * before touching the filesystem. Read tools are both lexically and
 * realpath-confined to the workspace root and return bounded output. Write
 * tools require explicit launcher approval via --approved.
 *
 * Run:   node server.ts --workspace /path/to/repo --approved run_sql
 * Needs: Node 22.18+ (runs TypeScript natively) or `tsc` for older runtimes.
 */

import { readdir, readFile, realpath, stat } from "node:fs/promises";
import {
  dirname,
  join,
  matchesGlob,
  relative,
  resolve,
  sep,
} from "node:path";
import { fileURLToPath } from "node:url";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import { loadPolicy, ToolGuard } from "./guard.ts";

interface Options {
  policy: string;
  workspace: string;
  approved: string[];
}

const HERE = dirname(fileURLToPath(import.meta.url));
const DEFAULT_POLICY = resolve(HERE, "..", "mcp-tool-policy.json");
const MAX_LIST = 200;
const MAX_LINES = 400;

function parseArgs(argv: string[]): Options {
  const options: Options = {
    policy: DEFAULT_POLICY,
    workspace: ".",
    approved: [],
  };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--policy") options.policy = argv[i + 1] ?? DEFAULT_POLICY;
    if (argv[i] === "--workspace") options.workspace = argv[i + 1] ?? ".";
    if (argv[i] === "--approved") {
      options.approved = (argv[i + 1] ?? "").split(",").filter(Boolean);
    }
  }
  return options;
}

function text(body: string, isError = false): CallToolResult {
  return { content: [{ type: "text", text: body }], isError };
}

function isInsideRoot(rootReal: string, candidateReal: string): boolean {
  return (
    candidateReal === rootReal || candidateReal.startsWith(`${rootReal}${sep}`)
  );
}

async function resolveConfined(
  rootReal: string,
  relPath: string,
): Promise<string | null> {
  const lexical = resolve(rootReal, relPath);
  if (!isInsideRoot(rootReal, lexical)) return null;
  try {
    const resolved = await realpath(lexical);
    return isInsideRoot(rootReal, resolved) ? resolved : null;
  } catch {
    return null;
  }
}

async function listFiles(
  rootReal: string,
  glob: string,
  baseRel: string,
): Promise<string[] | null> {
  const baseReal = await resolveConfined(rootReal, baseRel);
  if (baseReal === null) return null;
  const entries = await readdir(baseReal, {
    recursive: true,
    withFileTypes: true,
  });
  const matched: string[] = [];
  for (const entry of entries) {
    // Symlinks are kept in the candidate set so the realpath check below can keep the
    // ones that resolve inside the workspace and drop the ones that escape (parity with Python).
    if (!entry.isFile() && !entry.isSymbolicLink()) continue;
    const full = join(entry.parentPath, entry.name);
    if (full.split(sep).includes(".git")) continue;
    const real = await realpath(full).catch(() => null);
    if (real === null || !isInsideRoot(rootReal, real)) continue;
    const info = await stat(real).catch(() => null);
    if (info === null || !info.isFile()) continue;
    const relFromBase = relative(baseReal, full);
    if (matchesGlob(relFromBase, glob)) {
      matched.push(relative(rootReal, full));
    }
  }
  return matched.sort().slice(0, MAX_LIST);
}

async function main(): Promise<void> {
  const options = parseArgs(process.argv.slice(2));
  const policy = loadPolicy(options.policy);
  const rootReal = await realpath(resolve(options.workspace));
  const guard = new ToolGuard(policy, new Set(options.approved));
  const server = new McpServer({ name: policy.server, version: "0.1.0" });

  const read = {
    readOnlyHint: true,
    destructiveHint: false,
    idempotentHint: true,
    openWorldHint: false,
  };
  const write = {
    readOnlyHint: false,
    destructiveHint: true,
    idempotentHint: false,
    openWorldHint: false,
  };

  const check = (tool: string, args: Record<string, unknown>) => {
    const reason = guard.decide(tool, args);
    return reason === null ? null : text(`DENIED [${tool}]: ${reason}`, true);
  };

  server.registerTool(
    "list_files",
    {
      title: "List files",
      description: "List files under PATH matching GLOB (max 200).",
      inputSchema: {
        path: z.string().default("."),
        glob: z.string().default("**/*"),
      },
      annotations: read,
    },
    async (args) => {
      const denied = check("list_files", args);
      if (denied !== null) return denied;
      const hits = await listFiles(rootReal, args.glob, args.path);
      if (hits === null) {
        return text(`DENIED [list_files]: path '${args.path}' escapes workspace`, true);
      }
      return text(hits.join("\n") || "no files");
    },
  );

  server.registerTool(
    "read_file",
    {
      title: "Read a file",
      description: "Return lines START..END of PATH (END cap 400).",
      inputSchema: {
        path: z.string(),
        start: z.number().int().min(1).default(1),
        end: z.number().int().min(1).default(200),
      },
      annotations: read,
    },
    async (args) => {
      const denied = check("read_file", args);
      if (denied !== null) return denied;
      const target = await resolveConfined(rootReal, args.path);
      if (target === null) {
        return text(
          `DENIED [read_file]: resolved path '${args.path}' escapes workspace or does not exist`,
          true,
        );
      }
      const info = await stat(target).catch(() => null);
      if (info === null || !info.isFile()) {
        // Directories, FIFOs, sockets and devices: reading a FIFO would block the tool
        // call forever, so only regular files reach readFile().
        return text(`ERROR: not a regular file: ${args.path}`, true);
      }
      const end = Math.min(args.end, MAX_LINES);
      try {
        const body = await readFile(target, "utf8");
        const lines = body.split("\n");
        if (args.start > lines.length) {
          return text(`ERROR: START beyond ${lines.length} lines`, true);
        }
        const selected = lines.slice(args.start - 1, end);
        const numbered = selected.map(
          (line, idx) => `${String(args.start + idx).padStart(5)}  ${line}`,
        );
        return text(numbered.join("\n"));
      } catch (error) {
        const name = (error as Error).name;
        return text(`ERROR: ${name} reading ${args.path}`, true);
      }
    },
  );

  server.registerTool(
    "search_text",
    {
      title: "Search file contents",
      description: "Regex-search files under PATH; returns file:line:text rows.",
      inputSchema: {
        query: z.string(),
        path: z.string().default("."),
        max_results: z.number().int().min(1).default(20),
      },
      annotations: read,
    },
    async (args) => {
      const denied = check("search_text", args);
      if (denied !== null) return denied;
      let pattern: RegExp;
      try {
        pattern = new RegExp(args.query);
      } catch (error) {
        return text(
          `ERROR: invalid regex: ${(error as Error).message}`,
          true,
        );
      }
      const baseReal = await resolveConfined(rootReal, args.path);
      if (baseReal === null) {
        return text(
          `DENIED [search_text]: path '${args.path}' escapes workspace`,
          true,
        );
      }
      const entries = await readdir(baseReal, {
        recursive: true,
        withFileTypes: true,
      });
      const rows: string[] = [];
      for (const entry of entries) {
        if (!entry.isFile() && !entry.isSymbolicLink()) continue;
        const full = join(entry.parentPath, entry.name);
        if (full.split(sep).includes(".git")) continue;
        const real = await realpath(full).catch(() => null);
        if (real === null || !isInsideRoot(rootReal, real)) continue;
        const info = await stat(real).catch(() => null);
        if (info === null || !info.isFile()) continue;
        const body = await readFile(real, "utf8").catch(() => null);
        if (body === null) continue;
        body.split("\n").forEach((line, index) => {
          if (pattern.test(line) && rows.length < args.max_results) {
            const rel = relative(rootReal, full);
            rows.push(`${rel}:${index + 1}:${line.slice(0, 160)}`);
          }
        });
        if (rows.length >= args.max_results) break;
      }
      return text(rows.join("\n") || "no matches");
    },
  );

  server.registerTool(
    "run_sql",
    {
      title: "Run one SQL statement",
      description: "Execute SQL against the app database (write tool).",
      inputSchema: { sql: z.string() },
      annotations: write,
    },
    async (args) => {
      const denied = check("run_sql", args);
      if (denied !== null) return denied;
      // Replace with your parameterized database client call.
      return text(`EXECUTED (approved): ${args.sql.slice(0, 120)}`);
    },
  );

  await server.connect(new StdioServerTransport());
  console.error(`${policy.server} ready (workspace: ${rootReal})`);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
