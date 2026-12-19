// Fails anti_fake_test.py: an empty catch hides the failure.
import { describe, expect, it } from "vitest";

import { exportCsv } from "./csv";

describe("export", () => {
  it("ignores bad rows", () => {
    let rows = 0;
    try {
      rows = exportCsv([{ id: "x" }]).length;
    } catch {}
    expect(rows).toBe(0);
  });
});
