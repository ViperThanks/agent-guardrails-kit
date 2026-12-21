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

import { createReadStream } from "node:fs";
import { readdir, realpath, stat } from "node:fs/promises";
import {
  dirname,
  join,
  matchesGlob,
  relative,
  resolve,
  sep,
} from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { Worker } from "node:worker_threads";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import { loadPolicy, ToolGuard } from "./guard.ts";
import { validateSearchQuery } from "./regex_safety.ts";
import type { SearchJob, SearchWorkerResult } from "./search_worker.ts";

interface Options {
  policy: string;
  workspace: string;
  approved: string[];
}

const HERE = dirname(fileURLToPath(import.meta.url));
const DEFAULT_POLICY = resolve(HERE, "..", "mcp-tool-policy.json");

// 输出上限常量：必须与 mcp-tool-policy.json 的 output_cap 完全一致，
// gates/policy-drift/policy_check.py 会在 CI 中校验二者不漂移；运行时优先消费策略值。
const MAX_LIST = 200;
const MAX_LIST_BYTES = 65536;
const MAX_LINES = 400;
const MAX_LINE_BYTES = 2000;
const MAX_READ_BYTES = 65536;
const MAX_SEARCH_RESULTS = 50;
const MAX_SEARCH_LINE_BYTES = 160;
const MAX_SEARCH_BYTES = 65536;
const MAX_SQL_CHARS = 120;

// 单文件大小上限：超过 2 MB 的文件不整文件读入内存，防止撑爆 server RSS。
const MAX_FILE_BYTES = 2_000_000;
// 正则搜索硬超时：超时后终止 worker 线程，避免灾难性回溯阻塞事件循环（毫秒）。
const SEARCH_TIMEOUT_MS = 2000;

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

/** 按 UTF-8 字节上限截断字符串，保证不会切断多字节字符。 */
function truncateUtf8(value: string, maxBytes: number): string {
  const buffer = Buffer.from(value, "utf8");
  if (buffer.length <= maxBytes) return value;
  return buffer.subarray(0, maxBytes).toString("utf8");
}

/** 截断超长单行并标记被省略的 UTF-8 字节数，防止压缩产物单行撑爆响应。 */
function truncateLine(line: string, maxBytes: number): string {
  const buffer = Buffer.from(line, "utf8");
  if (buffer.length <= maxBytes) return line;
  const cut = buffer.subarray(0, maxBytes).toString("utf8");
  const omitted = buffer.length - Buffer.byteLength(cut, "utf8");
  return `${cut}…[+${omitted} bytes]`;
}

/** 按 UTF-8 字节上限拼接多行响应，超限时尽早停止并附加截断标记。 */
function joinWithByteCap(
  lines: string[],
  maxBytes: number,
  sep = "\n",
): string {
  const parts: string[] = [];
  let used = 0;
  const sepBytes = Buffer.byteLength(sep, "utf8");
  for (const line of lines) {
    const lineBytes = Buffer.byteLength(line, "utf8");
    const extra = lineBytes + (parts.length > 0 ? sepBytes : 0);
    if (used + extra > maxBytes) {
      const marker = "…[truncated: output byte cap reached]";
      const markerBytes = Buffer.byteLength(marker, "utf8");
      if (parts.length === 0) return truncateUtf8(line, maxBytes);
      if (used + sepBytes + markerBytes <= maxBytes) parts.push(marker);
      break;
    }
    parts.push(line);
    used += extra;
  }
  return parts.join(sep);
}

function isInsideRoot(rootReal: string, candidateReal: string): boolean {
  return (
    candidateReal === rootReal || candidateReal.startsWith(`${rootReal}${sep}`)
  );
}

/** realpath 路径围栏：解析 relPath 并拒绝逃出工作区根目录的路径与符号链接。 */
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

/** 列出工作区真实路径命中的文件，按 glob 过滤并截断到策略给定的 maxEntries。 */
async function listFiles(
  rootReal: string,
  glob: string,
  baseRel: string,
  maxEntries: number,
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
  return matched.sort().slice(0, maxEntries);
}

/** 启动带硬超时的搜索 worker；超时或异常时强制 terminate() 并返回错误结果。 */
function runSearch(job: SearchJob): Promise<SearchWorkerResult> {
  return new Promise((resolvePromise) => {
    const worker = new Worker(new URL("./search_worker.ts", import.meta.url), {
      workerData: job,
    });
    let settled = false;
    const finish = (result: SearchWorkerResult): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      void worker.terminate().finally(() => resolvePromise(result));
    };
    const timer = setTimeout(() => {
      finish({
        ok: false,
        error: `search timed out after ${SEARCH_TIMEOUT_MS}ms`,
      });
    }, SEARCH_TIMEOUT_MS);
    worker.once("message", (message: SearchWorkerResult) => finish(message));
    worker.once("error", (error: Error) =>
      finish({ ok: false, error: `search failed: ${error.name}` }),
    );
    worker.once("exit", (code: number) => {
      finish({ ok: false, error: `search worker exited with code ${code}` });
    });
  });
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

  /** 调用 ToolGuard；拒绝时返回 isError=true 的响应，允许时返回 null。 */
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
      // 职责：列目录并只返回工作区真实路径命中的条目，条数与字节上限取自策略 output_cap。
      const denied = check("list_files", args);
      if (denied !== null) return denied;
      const caps = guard.outputCap("list_files");
      const maxEntries = caps.max_entries ?? MAX_LIST;
      const maxBytes = caps.max_bytes ?? MAX_LIST_BYTES;
      const hits = await listFiles(rootReal, args.glob, args.path, maxEntries);
      if (hits === null) {
        return text(`DENIED [list_files]: path '${args.path}' escapes workspace`, true);
      }
      return text(joinWithByteCap(hits, maxBytes) || "no files");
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
      // 职责：按策略上限流式读取指定行范围；超 2 MB 文件直接报错，单行与整响应均按字节截断。
      const denied = check("read_file", args);
      if (denied !== null) return denied;
      const caps = guard.outputCap("read_file");
      const maxLines = caps.max_lines ?? MAX_LINES;
      const maxLineBytes = caps.max_line_bytes ?? MAX_LINE_BYTES;
      const maxBytes = caps.max_bytes ?? MAX_READ_BYTES;
      const target = await resolveConfined(rootReal, args.path);
      if (target === null) {
        return text(
          `DENIED [read_file]: resolved path '${args.path}' escapes workspace or does not exist`,
          true,
        );
      }
      const info = await stat(target).catch(() => null);
      if (info === null || !info.isFile()) {
        // Directories, FIFOs, sockets and devices: reading a FIFO would block the
        // tool call forever, so only regular files reach the streaming reader.
        return text(`ERROR: not a regular file: ${args.path}`, true);
      }
      if (info.size > MAX_FILE_BYTES) {
        return text(
          `ERROR: file exceeds ${MAX_FILE_BYTES} bytes: ${args.path}`,
          true,
        );
      }
      const limitEnd = Math.min(args.end, maxLines);
      if (limitEnd < args.start) return text("");
      const selected: string[] = [];
      let linesSeen = 0;
      const input = createReadStream(target, { encoding: "utf8" });
      const rl = createInterface({ input, crlfDelay: Infinity });
      try {
        // 流式按行读取到 end 即停，不把整文件读入内存。
        for await (const raw of rl) {
          linesSeen += 1;
          if (linesSeen < args.start) continue;
          selected.push(truncateLine(raw, maxLineBytes));
          if (linesSeen >= limitEnd) break;
        }
      } catch (error) {
        const name = (error as Error).name;
        return text(`ERROR: ${name} reading ${args.path}`, true);
      } finally {
        rl.close();
        input.destroy();
      }
      if (linesSeen < args.start) {
        return text(`ERROR: START beyond ${linesSeen} lines`, true);
      }
      const numbered = selected.map(
        (line, idx) => `${String(args.start + idx).padStart(5)}  ${line}`,
      );
      return text(joinWithByteCap(numbered, maxBytes));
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
      // 职责：先做查询长度/嵌套量词预检，再把正则匹配放到可超时终止的 worker 中执行。
      const denied = check("search_text", args);
      if (denied !== null) return denied;
      const invalid = validateSearchQuery(args.query);
      if (invalid !== null) {
        return text(`ERROR: ${invalid}`, true);
      }
      try {
        new RegExp(args.query);
      } catch (error) {
        return text(
          `ERROR: invalid regex: ${(error as Error).message}`,
          true,
        );
      }
      const caps = guard.outputCap("search_text");
      const capResults = caps.max_results ?? MAX_SEARCH_RESULTS;
      const maxLineBytes = caps.max_line_bytes ?? MAX_SEARCH_LINE_BYTES;
      const maxBytes = caps.max_bytes ?? MAX_SEARCH_BYTES;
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
      }).catch(() => null);
      if (entries === null) {
        return text(`ERROR: cannot list ${args.path}`, true);
      }
      const files: Array<{ real: string; rel: string }> = [];
      for (const entry of entries) {
        if (!entry.isFile() && !entry.isSymbolicLink()) continue;
        const full = join(entry.parentPath, entry.name);
        if (full.split(sep).includes(".git")) continue;
        const real = await realpath(full).catch(() => null);
        if (real === null || !isInsideRoot(rootReal, real)) continue;
        const info = await stat(real).catch(() => null);
        if (info === null || !info.isFile() || info.size > MAX_FILE_BYTES) {
          continue;
        }
        files.push({ real, rel: relative(rootReal, full) });
      }
      const result = await runSearch({
        files,
        query: args.query,
        maxResults: Math.min(args.max_results, capResults),
        maxLineBytes,
        maxFileBytes: MAX_FILE_BYTES,
      });
      if (!result.ok) {
        return text(`ERROR: ${result.error ?? "search failed"}`, true);
      }
      const rows = result.rows ?? [];
      return text(joinWithByteCap(rows, maxBytes) || "no matches");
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
      // 职责：写工具必须经启动参数显式审批，并且输出按策略 max_chars 截断。
      const denied = check("run_sql", args);
      if (denied !== null) return denied;
      const caps = guard.outputCap("run_sql");
      const maxChars = caps.max_chars ?? MAX_SQL_CHARS;
      // Replace with your parameterized database client call.
      return text(`EXECUTED (approved): ${args.sql.slice(0, maxChars)}`);
    },
  );

  await server.connect(new StdioServerTransport());
  console.error(`${policy.server} ready (workspace: ${rootReal})`);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
