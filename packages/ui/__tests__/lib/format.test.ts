import { afterEach, describe, expect, it, vi } from "vitest";
import {
  disambiguateBasenames,
  formatAgeDays,
  formatBytes,
  formatCompact,
  formatDate,
  formatDateTime,
  formatDateWith,
  formatPercent,
  formatRelativeTime,
  formatRelativeTimeOrNull,
  formatShortDate,
  getDisplayTimeZone,
  isTimeZone,
  setDisplayTimeZone,
  parseDate,
  relativeTimeParts,
  truncatePath,
} from "../../src/lib/format";

describe("disambiguateBasenames", () => {
  it("keeps the bare basename when nothing collides", () => {
    const labels = disambiguateBasenames(["src/parser.rs", "src/lexer.rs"]);
    expect(labels.get("src/parser.rs")).toBe("parser.rs");
    expect(labels.get("src/lexer.rs")).toBe("lexer.rs");
  });

  it("adds the parent directory to separate a collision", () => {
    const labels = disambiguateBasenames(["src/css/mod.rs", "src/text/mod.rs"]);
    expect(labels.get("src/css/mod.rs")).toBe("css/mod.rs");
    expect(labels.get("src/text/mod.rs")).toBe("text/mod.rs");
  });

  it("walks past one parent when the parent collides too", () => {
    // The case the previous single-level logic got wrong: both are `a/mod.rs`.
    const labels = disambiguateBasenames(["x/a/mod.rs", "y/a/mod.rs"]);
    expect(labels.get("x/a/mod.rs")).toBe("x/a/mod.rs");
    expect(labels.get("y/a/mod.rs")).toBe("y/a/mod.rs");
  });

  it("lengthens only the paths still tied, not the whole set", () => {
    const labels = disambiguateBasenames(["x/a/mod.rs", "y/a/mod.rs", "src/lexer.rs"]);
    expect(labels.get("src/lexer.rs")).toBe("lexer.rs");
    expect(labels.get("x/a/mod.rs")).toBe("x/a/mod.rs");
  });

  it("handles a bare filename with no directory", () => {
    const labels = disambiguateBasenames(["README.md", "docs/README.md"]);
    expect(labels.get("README.md")).toBe("README.md");
    expect(labels.get("docs/README.md")).toBe("docs/README.md");
  });

  it("deduplicates repeated paths and tolerates an empty set", () => {
    expect(disambiguateBasenames([]).size).toBe(0);
    const labels = disambiguateBasenames(["src/mod.rs", "src/mod.rs"]);
    expect(labels.size).toBe(1);
    expect(labels.get("src/mod.rs")).toBe("mod.rs");
  });
});

describe("truncatePath", () => {
  it("leaves a path that fits unchanged", () => {
    expect(truncatePath("src/lib/format.ts", 60)).toBe("src/lib/format.ts");
  });

  // Note: this returns the FEWEST trailing segments that fit, not the most, so
  // it does not match its own docstring example. Pinning actual behaviour here;
  // changing it would move 26 call sites and belongs in its own change.
  it("drops leading segments until the path fits", () => {
    expect(truncatePath("src/very/long/path/file.py", 22)).toBe("…/path/file.py");
  });

  it("falls back to the filename alone when no segment pair fits", () => {
    expect(truncatePath("src/very/long/path/file.py", 12)).toBe("…/file.py");
  });

  it("truncates from the left when even the filename overflows", () => {
    expect(truncatePath("src/a-very-long-filename.py", 10)).toBe("…lename.py");
  });
});

describe("formatCompact", () => {
  it("leaves counts below one thousand unchanged", () => {
    expect(formatCompact(0)).toBe("0");
    expect(formatCompact(999)).toBe("999");
  });

  it("shortens thousands and millions without unnecessary decimal zeroes", () => {
    expect(formatCompact(1_000)).toBe("1K");
    expect(formatCompact(98_432)).toBe("98.4K");
    expect(formatCompact(999_999)).toBe("1M");
    expect(formatCompact(1_234_567)).toBe("1.2M");
  });
});

describe("formatAgeDays", () => {
  it("formats ages shorter than a month in days", () => {
    expect(formatAgeDays(0.5)).toBe("< 1 day");
    expect(formatAgeDays(1)).toBe("1 day");
    expect(formatAgeDays(18)).toBe("18 days");
  });

  it("splits sub-year ages into months and days", () => {
    expect(formatAgeDays(45)).toBe("1 month 15 days");
  });

  it("splits longer ages into years and months", () => {
    expect(formatAgeDays(365)).toBe("1 year");
    expect(formatAgeDays(400)).toBe("1 year 1 month");
    expect(formatAgeDays(725)).toBe("2 years");
    expect(formatAgeDays(730)).toBe("2 years");
    expect(formatAgeDays(1_000)).toBe("2 years 9 months");
  });
});

describe("formatPercent", () => {
  it("rounds ratios to whole percentages by default", () => {
    expect(formatPercent(0.873)).toBe("87%");
    expect(formatPercent(1)).toBe("100%");
    expect(formatPercent(0)).toBe("0%");
  });

  it("supports fixed decimal places", () => {
    expect(formatPercent(0.8734, 1)).toBe("87.3%");
  });

  it("returns an em dash for non-finite input", () => {
    expect(formatPercent(Number.NaN)).toBe("—");
    expect(formatPercent(Number.POSITIVE_INFINITY)).toBe("—");
  });
});

describe("formatBytes", () => {
  it("formats common storage sizes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1_048_576)).toBe("1.0 MB");
    expect(formatBytes(1_073_741_824)).toBe("1.0 GB");
  });

  it("uses whole numbers for values >= 10 in a unit", () => {
    expect(formatBytes(10 * 1024)).toBe("10 KB");
  });

  it("returns an em dash for invalid input", () => {
    expect(formatBytes(-1)).toBe("—");
    expect(formatBytes(Number.NaN)).toBe("—");
  });
});

describe("parseDate", () => {
  it("treats a bare ISO string (no tz suffix) as UTC", () => {
    // "2026-08-21T13:23:33" must mean 13:23 UTC, not local time.
    expect(parseDate("2026-08-21T13:23:33").toISOString()).toBe(
      "2026-08-21T13:23:33.000Z",
    );
  });

  it("keeps an explicit Z or offset as-is", () => {
    expect(parseDate("2026-08-21T13:23:33Z").toISOString()).toBe(
      "2026-08-21T13:23:33.000Z",
    );
    expect(parseDate("2026-08-21T21:23:33+08:00").toISOString()).toBe(
      "2026-08-21T13:23:33.000Z",
    );
  });

  it("passes Date instances through unchanged", () => {
    const d = new Date("2026-08-21T13:23:33Z");
    expect(parseDate(d)).toBe(d);
  });
});

describe("formatDate / formatDateTime default to UTC, not the runtime zone", () => {
  it("renders the bare API string as the same wall-clock in UTC", () => {
    // With a plain `new Date("2026-08-21T13:23:33")`, a UTC+8 browser would
    // render 21:23 on the 21st as the local reading of 13:23 UTC. Parsing as
    // UTC and pinning timeZone: "UTC" keeps the shown wall-clock fixed at the
    // value the API returned.
    expect(formatDate("2026-08-21T13:23:33")).toBe("Aug 21, 2026");
    expect(formatDateTime("2026-08-21T13:23:33")).toBe("Aug 21, 2026, 1:23 PM UTC");
  });

  it("renders an explicit Z timestamp at the same UTC wall-clock", () => {
    expect(formatDate("2026-08-21T13:23:33Z")).toBe("Aug 21, 2026");
    expect(formatDateTime("2026-08-21T13:23:33Z")).toBe("Aug 21, 2026, 1:23 PM UTC");
  });
});

describe("formatDate / formatDateTime in the viewer's display zone", () => {
  afterEach(() => setDisplayTimeZone("UTC"));

  it("renders an instant in the zone set as the display zone", () => {
    setDisplayTimeZone("America/New_York");
    // 02:30 UTC on the 21st is still the evening of the 20th in New York.
    expect(formatDate("2026-08-21T02:30:00Z")).toBe("Aug 20, 2026");
    expect(formatDateTime("2026-08-21T02:30:00Z")).toBe("Aug 20, 2026, 10:30 PM");
    setDisplayTimeZone("Asia/Kolkata");
    expect(formatDateTime("2026-08-21T13:23:33")).toBe("Aug 21, 2026, 6:53 PM");
    // A day with no time is a UTC day in every zone, and says so.
    expect(formatDateTime("2026-08-21")).toBe("Aug 21, 2026, 12:00 AM UTC");
  });

  it("keeps a date-only day on that day in every zone", () => {
    // A server-chosen day, often a UTC-day bucket: never shifted a day back.
    setDisplayTimeZone("America/Los_Angeles");
    expect(formatDate("2026-11-01")).toBe("Nov 1, 2026");
  });

  it("lets a caller pin a zone for a label that must not move", () => {
    setDisplayTimeZone("America/Los_Angeles");
    expect(formatDateWith("2026-11-02T00:00:00Z", { month: "short", day: "numeric", timeZone: "UTC" })).toBe(
      "Nov 2",
    );
  });

  it("falls back to UTC for a zone Intl does not know", () => {
    setDisplayTimeZone("Mars/Olympus_Mons");
    expect(getDisplayTimeZone()).toBe("UTC");
    setDisplayTimeZone(null);
    expect(getDisplayTimeZone()).toBe("UTC");
  });

  it("validates zone names without throwing", () => {
    expect(isTimeZone("Europe/Berlin")).toBe(true);
    expect(isTimeZone("UTC")).toBe(true);
    expect(isTimeZone("Not/AZone")).toBe(false);
    expect(isTimeZone("")).toBe(false);
    expect(isTimeZone(42)).toBe(false);
  });
});

describe("formatDate / formatDateTime on a missing or unparseable date", () => {
  // Intl.DateTimeFormat.format throws a RangeError on an Invalid Date, so one
  // null row used to crash the whole table that rendered it.
  it.each([null, undefined, "", "not a date", new Date(Number.NaN)])(
    "renders %s as the empty-date mark instead of throwing",
    (value) => {
      expect(formatDate(value)).toBe("—");
      expect(formatDateTime(value)).toBe("—");
    },
  );
});

describe("relativeTimeParts rounds months and years", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  const ago = (days: number) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-18T12:00:00Z"));
    return relativeTimeParts(new Date(Date.now() - days * 86_400_000));
  };

  it("calls 54 days two months, not one", () => {
    expect(ago(54)).toEqual({ unit: "mo", value: 2 });
  });

  it("keeps weeks under five and caps months at eleven", () => {
    expect(ago(30)).toEqual({ unit: "w", value: 4 });
    expect(ago(40)).toEqual({ unit: "mo", value: 1 });
    expect(ago(360)).toEqual({ unit: "mo", value: 11 });
    expect(ago(400)).toEqual({ unit: "y", value: 1 });
  });
});

describe("formatRelativeTime: relative under 30 days, then a short date", () => {
  const NOW = new Date("2026-12-18T12:00:00Z");
  const daysAgo = (n: number) => new Date(NOW.getTime() - n * 86_400_000).toISOString();

  afterEach(() => {
    vi.useRealTimers();
    setDisplayTimeZone("UTC");
  });

  it("reads relative up to 29 days and as a date from 30 on", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    expect(formatRelativeTime(daysAgo(0))).toBe("just now");
    expect(formatRelativeTime(daysAgo(3))).toBe("3d ago");
    expect(formatRelativeTime(daysAgo(29))).toBe("4w ago");
    expect(formatRelativeTime(daysAgo(30))).toBe("Nov 18");
    expect(formatRelativeTime(daysAgo(54))).toBe("Oct 25");
    // Another year carries the year, so it never reads as this one.
    expect(formatRelativeTime("2025-11-23T09:00:00Z")).toBe("Nov 23, 2025");
  });

  it("rewords the relative buckets only, the date stays en-US", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    expect(formatRelativeTime(daysAgo(3), { d: "{value} 天前" })).toBe("3 天前");
    expect(formatRelativeTime(daysAgo(54), { d: "{value} 天前" })).toBe("Oct 25");
  });

  it("keeps the null-safe wrapper's fallback and future guard", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    expect(formatRelativeTimeOrNull(daysAgo(54))).toBe("Oct 25");
    expect(formatRelativeTimeOrNull(null, "")).toBe("");
    expect(formatRelativeTimeOrNull("2027-01-01T00:00:00Z")).toBe("—");
  });

  it("leaves relativeTimeParts' buckets as they were, for hosts that word them", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    expect(relativeTimeParts(daysAgo(54))).toEqual({ unit: "mo", value: 2 });
    expect(relativeTimeParts(daysAgo(400))).toEqual({ unit: "y", value: 1 });
  });
});

describe("formatShortDate", () => {
  afterEach(() => {
    vi.useRealTimers();
    setDisplayTimeZone("UTC");
  });

  it("drops the year inside the current year and keeps it outside", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-18T12:00:00Z"));
    expect(formatShortDate("2026-11-23T10:00:00Z")).toBe("Nov 23");
    expect(formatShortDate("2025-11-23T10:00:00Z")).toBe("Nov 23, 2025");
    expect(formatShortDate("2026-11-01")).toBe("Nov 1");
  });

  it("reads the day and the year in the display zone", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    // Already Jan 1 2027 in UTC, still Dec 31 2026 in New York.
    vi.setSystemTime(new Date("2027-01-01T02:00:00Z"));
    setDisplayTimeZone("America/New_York");
    expect(formatShortDate("2026-12-01T02:30:00Z")).toBe("Nov 30");
    setDisplayTimeZone("UTC");
    expect(formatShortDate("2026-12-01T02:30:00Z")).toBe("Dec 1, 2026");
  });

  it("keeps a date-only day and its year, whatever the zone", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    // Already Jan 1 2027 in Tokyo: a 2026 day carries its year.
    vi.setSystemTime(new Date("2026-12-31T16:00:00Z"));
    setDisplayTimeZone("Asia/Tokyo");
    expect(formatShortDate("2026-11-23")).toBe("Nov 23, 2026");
    setDisplayTimeZone("America/Los_Angeles");
    expect(formatShortDate("2026-11-23")).toBe("Nov 23");
    expect(formatRelativeTimeOrNull("2025-01-01")).toBe("Jan 1, 2025");
  });

  it.each([null, undefined, "", "not a date"])("renders %s as the empty-date mark", (value) => {
    expect(formatShortDate(value)).toBe("—");
  });
});
