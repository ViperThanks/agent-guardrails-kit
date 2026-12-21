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
import { Worker } from "node:worker_threads";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import { loadPolicy, ToolGuard } from "./guard.ts";
import { validateSearchQuery } from "./regex_safety.ts";
import type { SearchJob, SearchWorkerResult } from "./search_worker.ts";
import { classifyUtf8Buffer, truncateLine, truncateUtf8 } from "./text_bounds.ts";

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
const SEARCH_TIMEOUT_MS = 5000;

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

/** 工作区扫描命中的真实文件：real 用于读取，rel 为回传相对路径，full 保留原始路径。 */
interface WalkedFile {
  real: string;
  rel: string;
  full: string;
  size: number;
}

/**
 * 递归遍历 baseReal 下的文件：按 skipDirs 剪枝依赖/缓存/构建目录，
 * 对符号链接做 realpath 围栏校验，并捕获 readdir 错误避免泄露绝对路径。
 */
async function walkWorkspace(
  rootReal: string,
  baseReal: string,
  skipDirs: ReadonlySet<string>,
): Promise<WalkedFile[]> {
  const files: WalkedFile[] = [];
  const visit = async (dir: string): Promise<void> => {
    const entries = await readdir(dir, { withFileTypes: true }).catch(() => []);
    entries.sort((left, right) => left.name.localeCompare(right.name));
    for (const entry of entries) {
      if (skipDirs.has(entry.name)) continue;
      const full = join(dir, entry.name);
      if (entry.isDirectory()) {
        await visit(full);
        continue;
      }
      // 符号链接保留为候选，后续 realpath + stat 过滤越界与非普通文件。
      if (!entry.isFile() && !entry.isSymbolicLink()) continue;
      const real = await realpath(full).catch(() => null);
      if (real === null || !isInsideRoot(rootReal, real)) continue;
      const info = await stat(real).catch(() => null);
      if (info === null || !info.isFile()) continue;
      files.push({
        real,
        rel: relative(rootReal, full),
        full,
        size: info.size,
      });
    }
  };
  await visit(baseReal);
  return files;
}

/** 列出工作区真实路径命中的文件，按 glob 过滤并截断到策略给定的 maxEntries。 */
async function listFiles(
  rootReal: string,
  glob: string,
  baseRel: string,
  maxEntries: number,
  skipDirs: ReadonlySet<string>,
): Promise<string[] | null> {
  const baseReal = await resolveConfined(rootReal, baseRel);
  if (baseReal === null) return null;
  const walked = await walkWorkspace(rootReal, baseReal, skipDirs);
  const matched: string[] = [];
  for (const file of walked) {
    const relFromBase = relative(baseReal, file.full);
    if (matchesGlob(relFromBase, glob)) {
      matched.push(file.rel);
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
      const skipDirs = new Set(guard.skipDirs());
      const hits = await listFiles(
        rootReal,
        args.glob,
        args.path,
        maxEntries,
        skipDirs,
      );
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
        // 目录、FIFO、socket、设备等非普通文件直接拒绝：
        // 读取 FIFO 会永久阻塞工具调用，只有普通文件才进入读取流程。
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
      let buffer: Buffer;
      try {
        // 文件已受 2 MB 上限约束：按 Buffer 读入先校验 NUL / UTF-8，再按行切片。
        buffer = await readFile(target);
      } catch (error) {
        const name = (error as Error).name;
        return text(`ERROR: ${name} reading ${args.path}`, true);
      }
      // 只为本次读取范围（前 limitEnd 行）定位字节前缀：
      // 与 Python 流式读取一致，end 之后的 NUL/非法 UTF-8 不应让请求失败。
      let endOffset = buffer.length;
      let newlineCount = 0;
      for (let index = 0; index < buffer.length; index += 1) {
        if (buffer[index] !== 0x0a) continue;
        newlineCount += 1;
        if (newlineCount === limitEnd) {
          endOffset = index + 1;
          break;
        }
      }
      const prefix = buffer.subarray(0, endOffset);
      const classification = classifyUtf8Buffer(prefix);
      if (classification === "binary") {
        return text(`ERROR: binary file: ${args.path}`, true);
      }
      if (classification === "invalid") {
        return text(`ERROR: UnicodeDecodeError reading ${args.path}`, true);
      }
      const lines = prefix.toString("utf8").split("\n");
      // 末尾换行不产生幻影空行；每行去掉 CRLF 的 CR，与 Python rstrip("\r\n") 对齐。
      if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
      if (args.start > lines.length) {
        return text(`ERROR: START beyond ${lines.length} lines`, true);
      }
      const selected = lines
        .slice(args.start - 1, limitEnd)
        .map((line) => truncateLine(line.replace(/\r+$/, ""), maxLineBytes));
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
      const skipDirs = new Set(guard.skipDirs());
      const walked = await walkWorkspace(rootReal, baseReal, skipDirs);
      const files = walked
        .filter((file) => file.size <= MAX_FILE_BYTES)
        .map((file) => ({ real: file.real, rel: file.rel }));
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
