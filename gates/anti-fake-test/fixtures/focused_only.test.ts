// 负例：只应触发 anti_fake_test.py 的 focused 规则。
import { describe, expect, it } from "vitest";

describe("export", () => {
  it.only("runs alone", () => {
    expect(1 + 1).toBe(2);
  });
});
