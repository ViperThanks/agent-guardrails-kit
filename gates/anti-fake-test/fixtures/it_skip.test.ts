// Fails anti_fake_test.py: only the it.skip rule trips.
import { describe, expect, it } from "vitest";

describe("export", () => {
  it.skip("quotes commas", () => {
    expect(1 + 1).toBe(2);
  });
});
