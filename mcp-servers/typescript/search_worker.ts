/**
 * 正则搜索 worker：在独立线程中同步读取候选文件并逐行匹配，
 * 父线程可在外层超时后 terminate()，避免灾难性回溯阻塞 MCP 事件循环。
 */

import { readFileSync, statSync } from "node:fs";
import { parentPort, workerData } from "node:worker_threads";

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
    let body: string;
    try {
      const info = statSync(file.real);
      if (!info.isFile() || info.size > job.maxFileBytes) continue;
      body = readFileSync(file.real, "utf8");
    } catch {
      continue;
    }
    const lines = body.split("\n");
    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index] ?? "";
      if (!pattern.test(line)) continue;
      const cut = Buffer.from(line, "utf8")
        .subarray(0, job.maxLineBytes)
        .toString("utf8");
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
