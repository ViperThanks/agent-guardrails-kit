/**
 * 文本边界工具：二进制/非 UTF-8 判定与字节安全截断，
 * 供 server.ts 与 search_worker.ts 共用，保证双端对多字节字符的截断结果一致。
 */

import { TextDecoder } from "node:util";

/** UTF-8 内容分类：text 正常文本；binary 含 NUL；invalid 非法 UTF-8 字节序列。 */
export type Utf8Classification = "text" | "binary" | "invalid";

/** 判定 Buffer 是否为文本；NUL 按二进制拒绝，UTF-8 往返字节不一致按非法编码拒绝。 */
export function classifyUtf8Buffer(buffer: Buffer): Utf8Classification {
  if (buffer.includes(0)) return "binary";
  const decoded = buffer.toString("utf8");
  if (!buffer.equals(Buffer.from(decoded, "utf8"))) return "invalid";
  return "text";
}

/**
 * 按 UTF-8 字节上限解码 Buffer 前缀：若截断点落在多字节字符中间，
 * 从尾部最多回退 3 字节，丢弃残片而不是产生替换字符 U+FFFD。
 */
export function decodeUtf8Prefix(buffer: Buffer, maxBytes: number): string {
  const endLimit = Math.min(maxBytes, buffer.length);
  if (endLimit <= 0) return "";
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const lowest = Math.max(0, endLimit - 3);
  for (let end = endLimit; end >= lowest; end -= 1) {
    try {
      return decoder.decode(buffer.subarray(0, end));
    } catch {
      // 尾部是不完整的多字节序列，继续回退一个字节重试。
    }
  }
  return "";
}

/** 按 UTF-8 字节上限截断字符串，丢弃不完整的尾字节。 */
export function truncateUtf8(value: string, maxBytes: number): string {
  const buffer = Buffer.from(value, "utf8");
  if (buffer.length <= maxBytes) return value;
  return decodeUtf8Prefix(buffer, maxBytes);
}

/** 截断超长单行并标记被省略的 UTF-8 字节数，确保省略字节数与 Python 端一致。 */
export function truncateLine(line: string, maxBytes: number): string {
  const buffer = Buffer.from(line, "utf8");
  if (buffer.length <= maxBytes) return line;
  const cut = decodeUtf8Prefix(buffer, maxBytes);
  const omitted = buffer.length - Buffer.byteLength(cut, "utf8");
  return `${cut}…[+${omitted} bytes]`;
}
