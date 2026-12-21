/**
 * Runtime guard for MCP tools: default-deny, allow-listed arguments,
 * workspace path confinement, numeric parameter bounds, explicit launcher
 * approval for write tools, and sliding-window rate limiting.
 */

import { readFileSync } from "node:fs";
import { isAbsolute } from "node:path";

export interface ArgLimit {
  readonly min?: number;
  readonly max?: number;
}

/** 输出上限对象：键与数值由 mcp-tool-policy.json 定义，服务端据此裁剪响应。 */
export type OutputCap = Readonly<Record<string, number>>;

export interface ToolRule {
  readonly risk: "read" | "write";
  readonly readOnlyHint: boolean;
  readonly allowed_args: readonly string[];
  readonly arg_limits?: Readonly<Record<string, ArgLimit>>;
  readonly requires_approval?: boolean;
  readonly rate_limit_per_minute?: number;
  readonly output_cap?: OutputCap;
}

export interface Policy {
  readonly version?: number;
  readonly server: string;
  readonly default_decision: string;
  readonly skip_dirs?: readonly string[];
  readonly tools: Readonly<Record<string, ToolRule>>;
}

const PATH_KEYS = new Set(["path", "root", "file", "directory"]);
const SAFE_SEGMENT = /^[A-Za-z0-9._ -]+$/;
/** 策略未提供 skip_dirs 时的默认剪枝目录（与 Python 端保持一致）。 */
export const DEFAULT_SKIP_DIRS = [
  ".git",
  "node_modules",
  ".venv",
  "__pycache__",
  "dist",
] as const;

/** 读取策略文件并校验默认拒绝与工具非空，防止加载到宽松/空策略。 */
export function loadPolicy(file: string): Policy {
  const policy = JSON.parse(readFileSync(file, "utf8")) as Policy;
  if (policy.default_decision !== "deny") {
    throw new Error("policy default_decision must be 'deny'");
  }
  if (!policy.tools || Object.keys(policy.tools).length === 0) {
    throw new Error("policy declares no tools");
  }
  return policy;
}

/** 数值参数边界校验：只接受整数（拒绝小数/NaN/非数字）并落在 min/max 闭区间内。 */
export function withinLimits(value: unknown, bound: ArgLimit): boolean {
  if (typeof value !== "number" || !Number.isInteger(value)) return false;
  if (bound.min !== undefined && value < bound.min) return false;
  if (bound.max !== undefined && value > bound.max) return false;
  return true;
}

/**
 * 词法路径围栏：只接受工作区内的相对路径，拒绝绝对路径、`~`、反斜杠、NUL
 * 以及会逃出工作区的 `..`。
 */
export function pathOk(path: string): boolean {
  if (
    path.length === 0 ||
    isAbsolute(path) ||
    path.startsWith("~") ||
    path.includes("\\") ||
    path.includes("\0")
  ) {
    return false;
  }
  let depth = 0;
  for (const segment of path.split("/")) {
    if (segment === "" || segment === ".") continue;
    if (segment === "..") {
      if (depth === 0) return false;
      depth -= 1;
      continue;
    }
    if (!SAFE_SEGMENT.test(segment)) return false;
    depth += 1;
  }
  return true;
}

export class ToolGuard {
  private readonly policy: Policy;
  private readonly approved: Set<string>;
  private readonly clock: () => number;
  private readonly callLog = new Map<string, number[]>();
  private readonly skipDirList: readonly string[];

  constructor(
    policy: Policy,
    approved: Set<string> = new Set(),
    clock: () => number = () => Date.now() / 1000,
  ) {
    if (policy.default_decision !== "deny") {
      throw new Error("policy default_decision must be 'deny'");
    }
    if (!policy.tools || Object.keys(policy.tools).length === 0) {
      throw new Error("policy declares no tools");
    }
    this.policy = policy;
    this.approved = new Set(approved);
    this.clock = clock;
    const skipDirs = policy.skip_dirs ?? DEFAULT_SKIP_DIRS;
    if (
      !Array.isArray(skipDirs) ||
      skipDirs.some((item) => typeof item !== "string" || item.length === 0)
    ) {
      throw new Error("policy skip_dirs must be a list of non-empty directory names");
    }
    this.skipDirList = [...skipDirs];
  }

  /** 返回策略声明的遍历剪枝目录，供搜索/列目录工具跳过依赖与构建产物。 */
  skipDirs(): readonly string[] {
    return this.skipDirList;
  }

  /** 返回策略中某工具的结构化输出上限，供服务端实际消费（缺失时返回空对象）。 */
  outputCap(tool: string): OutputCap {
    const cap = this.policy.tools[tool]?.output_cap;
    if (cap === undefined || cap === null || typeof cap !== "object") {
      return {};
    }
    const result: Record<string, number> = {};
    for (const [key, value] of Object.entries(cap)) {
      if (typeof value === "number" && Number.isInteger(value)) {
        result[key] = value;
      }
    }
    return result;
  }

  /** 按顺序校验工具调用：工具白名单、参数白名单、审批、数值边界、路径围栏、限流；允许返回 null。 */
  decide(tool: string, args: Record<string, unknown>): string | null {
    const rule = this.policy.tools[tool];
    if (rule === undefined) return `'${tool}' is not in the policy`;

    const extra = Object.keys(args)
      .filter((key) => !rule.allowed_args.includes(key))
      .sort();
    if (extra.length > 0) {
      return `unexpected argument(s): ${extra.join(", ")}`;
    }

    if (rule.requires_approval === true && !this.approved.has(tool)) {
      return `'${tool}' needs human approval`;
    }

    for (const [key, bound] of Object.entries(rule.arg_limits ?? {})) {
      if (key in args && !withinLimits(args[key], bound)) {
        return `${key}=${String(args[key])} outside ${JSON.stringify(bound)}`;
      }
    }

    for (const [key, value] of Object.entries(args)) {
      if (PATH_KEYS.has(key) && !pathOk(String(value))) {
        return `${key}='${String(value)}' escapes the workspace`;
      }
    }

    if (rule.rate_limit_per_minute !== undefined) {
      if (!this.consumeRateSlot(tool, rule.rate_limit_per_minute)) {
        return `rate limit exceeded (${rule.rate_limit_per_minute}/min)`;
      }
    }

    return null;
  }

  /** 滑动窗口限流：只保留最近 60 秒时间戳，被拒绝的调用不占用配额。 */
  private consumeRateSlot(tool: string, limit: number): boolean {
    const now = this.clock();
    const cutoff = now - 60;
    const recent = (this.callLog.get(tool) ?? []).filter((ts) => ts > cutoff);
    if (recent.length >= limit) {
      this.callLog.set(tool, recent);
      return false;
    }
    recent.push(now);
    this.callLog.set(tool, recent);
    return true;
  }
}
