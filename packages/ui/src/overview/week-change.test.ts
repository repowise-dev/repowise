import { describe, expect, it } from "vitest";

import { weekEndedBefore } from "./week-change";

describe("weekEndedBefore", () => {
  const indexed = new Date("2026-10-24T18:00:00Z");

  it("names the day when the window ended before today", () => {
    expect(weekEndedBefore(indexed, new Date("2026-12-18T09:00:00Z"))).toBe("Oct 24");
  });

  it("keeps the last seven days for a window that ends today", () => {
    expect(weekEndedBefore(indexed, new Date("2026-10-24T23:59:00Z"))).toBeNull();
  });

  it("keeps the last seven days without a wall clock", () => {
    expect(weekEndedBefore(indexed, undefined)).toBeNull();
  });

  it("names no day for a window with no snapshot behind it", () => {
    expect(weekEndedBefore(new Date(0), new Date("2026-12-18T09:00:00Z"))).toBeNull();
  });
});
