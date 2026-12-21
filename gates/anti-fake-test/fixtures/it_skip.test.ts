// 负例：只应触发 anti_fake_test.py 的跳过规则。
import { describe, expect, it } from "vitest";

describe("export", () => {
  it.skip("quotes commas", () => {
    expect(1 + 1).toBe(2);
  });
});
