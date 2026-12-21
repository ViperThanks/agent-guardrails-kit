// 负例：只应触发 anti_fake_test.py 的 lint-off 规则。
import { describe, expect, it } from "vitest";

describe("export", () => {
  // @ts-ignore
  it("suppresses a type error", () => {
    expect(1 + 1).toBe(2);
  });
});
