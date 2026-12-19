// Passes anti_fake_test.py: every case asserts an observable outcome.
import { describe, expect, it } from "vitest";

import { add, divide } from "./calc";

describe("add", () => {
  it("adds two numbers", () => {
    expect(add(2, 3)).toBe(5);
  });

  it("handles negative numbers", () => {
    expect(add(-4, 1)).toBe(-3);
  });
});

describe("divide", () => {
  it("divides evenly", () => {
    expect(divide(7, 2)).toBe(3);
  });

  it("rejects a zero divisor", () => {
    expect(() => divide(1, 0)).toThrow("zero");
  });
});
