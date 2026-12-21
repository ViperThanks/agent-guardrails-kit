/**
 * 正则搜索 worker：在独立线程中同步读取候选文件并逐行匹配，
 * 父线程可在外层超时后 terminate()，避免灾难性回溯阻塞 MCP 事件循环。
 */

import { readFileSync, statSync } from "node:fs";
import { parentPort, workerData } from "node:worker_threads";
import { classifyUtf8Buffer, truncateUtf8 } from "./text_bounds.ts";

/** 父线程传入的搜索任务：候选文件已由主线程完成真实路径与围栏过滤。 */
export interface SearchJob {
  files: Array<{ real: string; rel: string }>;
  query: string;
  maxResults: number;
  maxLineBytes: number;
  maxFileBytes: number;
}

/** worker 回传结果：ok 为 true 时携带结果行，否则携带错误原因。 */
export interface SearchWorkerResult {
  ok: boolean;
  rows?: string[];
  error?: string;
}

const job = workerData as SearchJob;

try {
  const pattern = new RegExp(job.query);
  const rows: string[] = [];
  outer: for (const file of job.files) {
    let buffer: Buffer;
    try {
      const info = statSync(file.real);
      if (!info.isFile() || info.size > job.maxFileBytes) continue;
      buffer = readFileSync(file.real);
    } catch {
      continue;
    }
    // 二进制（含 NUL）与非法 UTF-8 文件直接跳过；与 Python 端 read_text 抛错跳过的口径一致。
    if (classifyUtf8Buffer(buffer) !== "text") continue;
    const body = buffer.toString("utf8");
    const lines = body.split("\n");
    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index] ?? "";
      if (!pattern.test(line)) continue;
      const cut = truncateUtf8(line, job.maxLineBytes);
      rows.push(`${file.rel}:${index + 1}:${cut}`);
      if (rows.length >= job.maxResults) break outer;
    }
  }
  const result: SearchWorkerResult = { ok: true, rows };
  parentPort?.postMessage(result);
} catch (error) {
  const result: SearchWorkerResult = {
    ok: false,
    error: `${(error as Error).name}: ${(error as Error).message}`,
  };
  parentPort?.postMessage(result);
}
