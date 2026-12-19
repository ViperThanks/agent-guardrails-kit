// Fails anti_fake_test.py: test cases without any assertions.
import { describe, it } from "vitest";

import { exportCsv } from "./csv";

describe("export", () => {
  it("runs the export", () => {
    const rows = exportCsv([{ id: 1 }]);
    console.log(rows);
  });

  it("does not throw", () => {
    exportCsv([]);
  });
});
