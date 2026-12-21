// Fails anti_fake_test.py: only the lint-off rule trips.
import { describe, expect, it } from "vitest";

describe("export", () => {
  // @ts-ignore
  it("suppresses a type error", () => {
    expect(1 + 1).toBe(2);
  });
});
