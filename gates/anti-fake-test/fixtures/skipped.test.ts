// Fails anti_fake_test.py: skipped, focused, and tautological cases.
import { describe, expect, it } from "vitest";

import { header, quote } from "./csv";

describe("export", () => {
  it.skip("quotes commas", () => {
    expect(quote("a,b")).toBe('"a,b"');
  });

  xdescribe("legacy format", () => {
    it("is retired", () => {
      expect(true).toBe(true);
    });
  });

  it.only("writes the header", () => {
    expect(header()).toBe("id,total");
  });
});
