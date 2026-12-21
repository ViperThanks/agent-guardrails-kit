/**
 * 搜索查询正则预检：限制查询长度并拒绝嵌套量词，配合 search_worker 的硬超时
 * 防止灾难性回溯（ReDoS）把单线程 MCP server 事件循环钉死。
 */

/** 查询最大字符数，与 Python 端保持一致。 */
export const MAX_QUERY_CHARS = 200;

/**
 * 启发式检测嵌套量词（如 `(a+)+`、`(.*)*`、`((a)+)+`）：
 * 分组内部含量词（+、*、{）且分组本身又被量词修饰时返回 true。
 */
export function hasNestedQuantifiers(pattern: string): boolean {
  const stack: boolean[] = [];
  let escaped = false;
  let inClass = false;
  for (let idx = 0; idx < pattern.length; idx += 1) {
    const ch = pattern[idx];
    if (escaped) {
      // 反斜杠后的下一个字符按字面量处理，跳过转义状态。
      escaped = false;
      continue;
    }
    if (ch === "\\") {
      // 遇到反斜杠进入转义状态，避免把转义括号误判为分组。
      escaped = true;
      continue;
    }
    if (inClass) {
      // 字符类 [...] 内部的括号/量词不构成分组结构，直到 ] 才恢复解析。
      if (ch === "]") inClass = false;
      continue;
    }
    if (ch === "[") {
      inClass = true;
      continue;
    }
    if (ch === "(") {
      stack.push(false);
      continue;
    }
    if (ch === ")") {
      // 弹栈得到当前分组内部是否含量词；若右括号后紧跟外层量词，说明出现嵌套量词。
      const inner = stack.pop() ?? false;
      const next = idx + 1 < pattern.length ? pattern[idx + 1] : "";
      if (inner && (next === "+" || next === "*" || next === "{")) {
        return true;
      }
      if (stack.length > 0) {
        // 否则把当前分组的量词信息向父分组传播，保证 ((a+))+ 也能被识别。
        stack[stack.length - 1] =
          (stack[stack.length - 1] ?? false) ||
          inner ||
          next === "+" ||
          next === "*" ||
          next === "{";
      }
      continue;
    }
    if ((ch === "+" || ch === "*" || ch === "{") && stack.length > 0) {
      stack[stack.length - 1] = true;
    }
  }
  return false;
}

/** 返回 null 表示查询通过预检，否则返回直接回传客户端的错误原因。 */
export function validateSearchQuery(query: string): string | null {
  if (query.length > MAX_QUERY_CHARS) {
    return `query exceeds ${MAX_QUERY_CHARS} characters`;
  }
  if (hasNestedQuantifiers(query)) {
    return "unsafe regex: nested quantifiers are not allowed";
  }
  return null;
}
