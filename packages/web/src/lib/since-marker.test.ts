// @vitest-environment jsdom

import { afterEach, describe, expect, it } from "vitest";
import {
  defaultWindow,
  keepSeenMarker,
  readSeenMarker,
  readVisitMarker,
  sinceParam,
  SEEN_CHANGES_PREFIX,
  windowCoversVisit,
} from "./since-marker";

afterEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("since marker", () => {
  it("is absent on a first visit, which opens on seven days", () => {
    expect(readSeenMarker("r1")).toBeNull();
    expect(defaultWindow(null)).toBe("7d");
    expect(defaultWindow("2026-12-09T06:59:15+00:00")).toBe("since");
  });

  it("keeps the newest change shown, per repository, and never moves back", () => {
    keepSeenMarker("r1", "2026-12-09T06:59:15+00:00");
    expect(readSeenMarker("r1")).toBe("2026-12-09T06:59:15+00:00");
    expect(readSeenMarker("r2")).toBeNull();
    keepSeenMarker("r1", "2026-12-01T00:00:00+00:00");
    expect(readSeenMarker("r1")).toBe("2026-12-09T06:59:15+00:00");
    keepSeenMarker("r1", "2026-12-10T00:00:00+00:00");
    expect(readSeenMarker("r1")).toBe("2026-12-10T00:00:00+00:00");
  });

  it("ignores a missing or unreadable time", () => {
    keepSeenMarker("r1", null);
    keepSeenMarker("r1", "not a date");
    expect(readSeenMarker("r1")).toBeNull();
    window.localStorage.setItem(`${SEEN_CHANGES_PREFIX}r1`, "garbage");
    expect(readSeenMarker("r1")).toBeNull();
  });

  it("asks for changes after the marker: the server's start is inclusive", () => {
    expect(sinceParam("2026-12-09T06:59:15+00:00")).toBe("2026-12-09T06:59:16.000Z");
  });

  it("holds the marker a visit started from, so coming back does not empty the window", () => {
    keepSeenMarker("r1", "2026-12-06T00:00:00+00:00");
    expect(readVisitMarker("r1")).toBe("2026-12-06T00:00:00+00:00");
    // The briefing rendered and moved the stored marker on.
    keepSeenMarker("r1", "2026-12-09T00:00:00+00:00");
    expect(readVisitMarker("r1")).toBe("2026-12-06T00:00:00+00:00");
    // A new session is a new visit.
    window.sessionStorage.clear();
    expect(readVisitMarker("r1")).toBe("2026-12-09T00:00:00+00:00");
  });

  it("holds a first visit as a first visit for the whole session", () => {
    expect(readVisitMarker("r1")).toBeNull();
    keepSeenMarker("r1", "2026-12-09T00:00:00+00:00");
    expect(readVisitMarker("r1")).toBeNull();
  });

  it("moves only for a window that reaches back to the visit's marker", () => {
    const marker = "2026-11-01T00:00:00+00:00";
    expect(windowCoversVisit(null, { kind: "7d", since: "2026-12-02T00:00:00+00:00" })).toBe(true);
    expect(windowCoversVisit(marker, { kind: "since", since: "2026-11-01T00:00:01+00:00" })).toBe(true);
    // Away a month, looked at seven days: the rest is still unseen.
    expect(windowCoversVisit(marker, { kind: "7d", since: "2026-12-02T00:00:00+00:00" })).toBe(false);
    expect(windowCoversVisit(marker, { kind: "30d", since: "2026-10-30T00:00:00+00:00" })).toBe(true);
  });
});
