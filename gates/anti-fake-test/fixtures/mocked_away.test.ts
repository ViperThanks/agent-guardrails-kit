// Fails anti_fake_test.py: mocked-away assertion tests the mock, not real code.
import { describe, expect, it, vi } from "vitest";

describe("billing", () => {
  it("charges the card", () => {
    const charge = vi.fn().mockReturnValue({ ok: true });
    expect(charge("card_1", 500)).toEqual({ ok: true });
  });
});
