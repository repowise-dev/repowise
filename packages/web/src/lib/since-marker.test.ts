// @vitest-environment jsdom

import { afterEach, describe, expect, it } from "vitest";
import {
  afterParam,
  defaultWindow,
  keepSeenMarker,
  markerDate,
  readSeenMarker,
  readVisitMarker,
  sinceParam,
  sinceQuery,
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

  it("asks from a time-only marker inclusive, so a change in the same second never drops out", () => {
    expect(sinceParam("2026-12-09T06:59:15+00:00")).toBe("2026-12-09T06:59:15.000Z");
    expect(afterParam("2026-12-09T06:59:15+00:00")).toBeUndefined();
  });

  it("keeps the briefing's cursor and asks by it", () => {
    const cursor = "2026-12-21T10:00:00.123456+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T06:59:15+00:00", cursor });
    const marker = readSeenMarker("r1")!;
    expect(sinceParam(marker)).toBe("2026-12-09T06:59:15.000Z");
    expect(afterParam(marker)).toBe(cursor);
    expect(defaultWindow(marker)).toBe("since");
    // A cursor counts what arrived, merged whenever: only a since window covers it.
    expect(windowCoversVisit(marker, { kind: "30d", since: "2026-12-01T00:00:00+00:00" })).toBe(false);
    expect(windowCoversVisit(marker, { kind: "since", since: "2026-12-09T06:59:15+00:00" })).toBe(true);
    // Shown as a date, never as the stored JSON.
    expect(markerDate(marker)).toBe("2026-12-09T06:59:15+00:00");
    expect(markerDate("2026-12-01T00:00:00+00:00")).toBe("2026-12-01T00:00:00+00:00");
    expect(markerDate(null)).toBeNull();
  });

  it("lets a 7 or 30 day window set the first cursor but never move a kept one", () => {
    const first = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { kind: "7d", until: "2026-12-09T00:00:00+00:00", cursor: first });
    expect(afterParam(readSeenMarker("r1")!)).toBe(first);
    // A later poll of the same 7 days, after an index stored a backdated change.
    keepSeenMarker("r1", { kind: "7d", until: "2026-12-09T00:00:00+00:00", cursor: "2026-12-21T11:00:00+00:00~abcdef12" });
    expect(afterParam(readSeenMarker("r1")!)).toBe(first);
    const next = "2026-12-21T11:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { kind: "since", until: "2026-12-09T00:00:00+00:00", cursor: next });
    expect(afterParam(readSeenMarker("r1")!)).toBe(next);
  });

  it("keeps a time-only marker time-only until a since window renders", () => {
    keepSeenMarker("r1", "2026-12-08T00:00:00+00:00");
    const cursor = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { kind: "30d", until: "2026-12-09T00:00:00+00:00", cursor });
    expect(afterParam(readSeenMarker("r1")!)).toBeUndefined();
    keepSeenMarker("r1", { kind: "since", until: "2026-12-09T00:00:00+00:00", cursor });
    expect(afterParam(readSeenMarker("r1")!)).toBe(cursor);
  });

  it("orders cursors to the microsecond", () => {
    const newer = "2026-12-21T10:00:00.123900+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor: newer });
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor: "2026-12-21T10:00:00.123400+00:00~abcdef12" });
    expect(afterParam(readSeenMarker("r1")!)).toBe(newer);
    const newest = "2026-12-21T10:00:00.1240+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor: newest });
    expect(afterParam(readSeenMarker("r1")!)).toBe(newest);
  });

  it("upgrades a time-only marker to a cursor, and never back", () => {
    keepSeenMarker("r1", "2026-12-09T06:59:15+00:00");
    const cursor = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T06:59:15+00:00", cursor });
    expect(afterParam(readSeenMarker("r1")!)).toBe(cursor);
    keepSeenMarker("r1", "2026-12-30T00:00:00+00:00");
    expect(afterParam(readSeenMarker("r1")!)).toBe(cursor);
  });

  it("moves a cursor forward only, and to a rewritten history at the same store time", () => {
    const newer = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor: newer });
    // A stale tab rendering an older briefing late.
    keepSeenMarker("r1", { until: "2026-12-10T00:00:00+00:00", cursor: "2026-12-20T00:00:00+00:00~abcdef12" });
    expect(afterParam(readSeenMarker("r1")!)).toBe(newer);
    // A force-push to older history: same store time, another newest head, an earlier until.
    const reset = "2026-12-21T10:00:00+00:00~0123abcd";
    keepSeenMarker("r1", { until: "2026-12-01T00:00:00+00:00", cursor: reset });
    expect(afterParam(readSeenMarker("r1")!)).toBe(reset);
    expect(sinceParam(readSeenMarker("r1")!)).toBe("2026-12-01T00:00:00.000Z");
  });

  it("takes an older cursor once the server says history was reset", () => {
    const seen = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor: seen });
    // A force-push dropped the newest stored change: the store now ends earlier.
    const older = "2026-12-20T09:00:00+00:00~0123abcd";
    keepSeenMarker("r1", { until: "2026-12-01T00:00:00+00:00", cursor: older, history_reset: true });
    expect(afterParam(readSeenMarker("r1")!)).toBe(older);
  });

  it("holds a cursor marker for the visit too", () => {
    const cursor = "2026-12-21T10:00:00+00:00~abcdef12";
    keepSeenMarker("r1", { until: "2026-12-09T00:00:00+00:00", cursor });
    const visit = readVisitMarker("r1");
    expect(visit && afterParam(visit)).toBe(cursor);
    keepSeenMarker("r1", { until: "2026-12-10T00:00:00+00:00", cursor: "2026-12-22T00:00:00+00:00~abcdef12" });
    expect(readVisitMarker("r1")).toBe(visit);
  });

  it("reads a broken JSON marker as none", () => {
    window.localStorage.setItem(`${SEEN_CHANGES_PREFIX}r1`, "{not json");
    expect(readSeenMarker("r1")).toBeNull();
    window.localStorage.setItem(`${SEEN_CHANGES_PREFIX}r1`, JSON.stringify({ at: "nope", cursor: "x" }));
    expect(readSeenMarker("r1")).toBeNull();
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

  it("moves a workspace's cursor by its newest repository", () => {
    const cursor = (at: Record<string, string>) =>
      btoa(JSON.stringify(Object.fromEntries(Object.entries(at).map(([r, t]) => [r, `${t}~abc`]))))
        .replace(/\+/g, "-")
        .replace(/\//g, "_")
        .replace(/=+$/, "");
    const until = "2026-12-20T00:00:00+00:00";
    const first = cursor({ a: "2026-12-10T00:00:00+00:00", b: "2026-12-20T00:00:00+00:00" });
    keepSeenMarker("workspace:x", { until, cursor: first });
    expect(afterParam(readSeenMarker("workspace:x")!)).toBe(first);
    const older = cursor({ a: "2026-12-10T00:00:00+00:00", b: "2026-12-19T00:00:00+00:00" });
    keepSeenMarker("workspace:x", { kind: "since", until, cursor: older });
    expect(afterParam(readSeenMarker("workspace:x")!)).toBe(first);
    const newer = cursor({ a: "2026-12-21T00:00:00+00:00", b: "2026-12-20T00:00:00+00:00" });
    keepSeenMarker("workspace:x", { kind: "since", until, cursor: newer });
    expect(afterParam(readSeenMarker("workspace:x")!)).toBe(newer);
  });

  it("asks a since window from the marker, and waits without one", () => {
    expect(sinceQuery("7d", null)).toEqual({ window: "7d" });
    expect(sinceQuery("since", null)).toBeNull();
    expect(sinceQuery("since", "2026-12-09T06:59:15+00:00")).toEqual({
      window: "since",
      since: "2026-12-09T06:59:15.000Z",
    });
  });
});
