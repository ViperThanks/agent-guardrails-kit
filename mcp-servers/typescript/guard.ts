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

export interface ToolRule {
  readonly risk: "read" | "write";
  readonly readOnlyHint: boolean;
  readonly allowed_args: readonly string[];
  readonly arg_limits?: Readonly<Record<string, ArgLimit>>;
  readonly requires_approval?: boolean;
  readonly rate_limit_per_minute?: number;
  readonly output_cap?: string;
}

export interface Policy {
  readonly version?: number;
  readonly server: string;
  readonly default_decision: string;
  readonly tools: Readonly<Record<string, ToolRule>>;
}

const PATH_KEYS = new Set(["path", "root", "file", "directory"]);
const SAFE_SEGMENT = /^[A-Za-z0-9._ -]+$/;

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

export function withinLimits(value: unknown, bound: ArgLimit): boolean {
  if (typeof value !== "number" || !Number.isInteger(value)) return false;
  if (bound.min !== undefined && value < bound.min) return false;
  if (bound.max !== undefined && value > bound.max) return false;
  return true;
}

/**
 * Accept only relative paths made of safe segments that remain inside the
 * workspace (no absolute path, no '~', no backslashes, no NUL, no escaping '..').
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
  }

  /** Return null when allowed, otherwise the human-readable denial reason. */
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
