import { expect, it } from "vitest";
import { deadCountText, hotCountText } from "../../src/graph/overlay-count.js";

it("counts flagged files among the drawn ones, and never says 0 hot files", () => {
  expect(hotCountText(0)).toBe("No drawn file is flagged as a hotspot");
  expect(hotCountText(1)).toBe("1 of the drawn files is flagged as a hotspot");
  expect(hotCountText(12)).toBe("12 of the drawn files are flagged as hotspots");
});

it("says how many dead files are left out, when the total is known", () => {
  expect(deadCountText(12, 37)).toContain("12 of 37 dead files in view");
  expect(deadCountText(37, 37)).toBe("Showing all 37 dead files");
  expect(deadCountText(1, 1)).toBe("Showing the one dead file");
  expect(deadCountText(1, null)).toBe("1 dead file in view");
  expect(deadCountText(12, null)).toBe("12 dead files in view");
});
