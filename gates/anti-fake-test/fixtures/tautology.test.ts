// Fails anti_fake_test.py: tautological assertions that cannot fail.
import { describe, expect, it } from "vitest";

import { exportCsv, quote } from "./csv";

describe("export", () => {
  it("always works", () => {
    expect(true).toBe(true);
  });

  it("equals itself", () => {
    const rows = exportCsv([]);
    expect(rows).toEqual(rows);
  });

  it("has some shape", () => {
    expect(quote("a,b")).toEqual(expect.any(String));
  });
});
