// Fails anti_fake_test.py: only the focused (.only) rule trips.
import { describe, expect, it } from "vitest";

describe("export", () => {
  it.only("runs alone", () => {
    expect(1 + 1).toBe(2);
  });
});
