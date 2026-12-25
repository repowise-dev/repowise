/**
 * Where a reader last looked at a repository's changes, kept in this browser.
 *
 * The local app has no accounts, so the "since you looked" marker lives in
 * localStorage, one per repository (and one per workspace). It is the briefing's `window.cursor`
 * (how far the change store had got, by identity) with `window.until` (the
 * newest change shown, for display), stored as JSON. "Since last visit" then
 * asks for the changes stored after the cursor, whatever their merge time:
 * one merged in the same second as a change already seen, one indexed later
 * or backdated, a release branch's PRs merged since. If history was rewritten
 * the server says so (`window.history_reset`). A marker from before cursors
 * (a bare ISO time) still works: it asks for changes merged at or after it,
 * and the next briefing shown replaces it with a cursor.
 * A browser with no marker starts on the last seven days.
 *
 * The marker moves only forward and only after a briefing has rendered, so a
 * visit that fails to load leaves the next one with the same window. A visit
 * is a browser tab's session: the marker it started from is kept in
 * sessionStorage, so coming back to the Overview from a change page, or
 * reloading it, shows the same window instead of an empty one. Every storage
 * call is best-effort: blocked site data reads as a first visit.
 */

import type { BriefingWindowKind } from "@/lib/api/changes";

/** Keys are `<prefix><repo id>`. */
export const SEEN_CHANGES_PREFIX = "repowise:changes-seen:";

function key(repoId: string): string {
  return `${SEEN_CHANGES_PREFIX}${repoId}`;
}

function parsed(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isFinite(t) ? t : null;
}

/** A stored marker read back: `at` always, `cursor` once a server sent one. */
interface Marker {
  at: string;
  cursor: string | null;
}

/** What a briefing's window offers to keep. */
export interface SeenWindow {
  /** The window's kind: only a `since` window moves a cursor once one is kept. */
  kind?: string;
  until?: string | null;
  cursor?: string | null;
  /** The marker's history is gone: its cursor gives way to this one, older or not. */
  history_reset?: boolean;
}

function readMarker(value: string | null | undefined): Marker | null {
  if (!value) return null;
  if (value.startsWith("{")) {
    try {
      const m = JSON.parse(value) as Partial<Marker>;
      if (typeof m.at !== "string" || parsed(m.at) == null) return null;
      return { at: m.at, cursor: typeof m.cursor === "string" && m.cursor ? m.cursor : null };
    } catch {
      return null;
    }
  }
  return parsed(value) == null ? null : { at: value, cursor: null };
}

/**
 * Where a cursor's store time sits, in microseconds, to keep the marker moving
 * forward only. `Date` keeps milliseconds, and two index runs can store
 * changes within one, so the fraction is read to the microsecond here.
 */
function cursorTime(cursor: string | null): number | null {
  if (!cursor) return null;
  const parts = workspaceCursor(cursor);
  if (parts) {
    const times = parts.flatMap((c) => cursorTime(c) ?? []);
    return times.length ? Math.max(...times) : null;
  }
  const stamp = cursor.split("~")[0];
  const fraction = /\.(\d+)/.exec(stamp)?.[1] ?? "";
  const ms = parsed(stamp.replace(/\.\d+/, ""));
  return ms == null ? null : ms * 1000 + Number(fraction.padEnd(6, "0").slice(0, 6));
}

/** A workspace's cursor holds one per repository, as base64url JSON; null for a repository's own. */
function workspaceCursor(cursor: string): string[] | null {
  if (!cursor.startsWith("eyJ")) return null;
  try {
    const each: unknown = JSON.parse(atob(cursor.replace(/-/g, "+").replace(/_/g, "/")));
    return Object.values(each as object).filter((c): c is string => typeof c === "string" && !c.startsWith("eyJ"));
  } catch {
    return null;
  }
}

/** The stored marker (opaque; pass it back to the helpers here), or null on a first visit or unreadable storage. */
export function readSeenMarker(repoId: string): string | null {
  try {
    const value = window.localStorage.getItem(key(repoId));
    return readMarker(value) == null ? null : value;
  } catch {
    return null;
  }
}

const VISIT_PREFIX = "repowise:changes-visit:";

/**
 * The marker this visit started from: read from localStorage on the visit's
 * first call, then the same answer for the rest of the session ("" stands for
 * none in sessionStorage).
 */
export function readVisitMarker(repoId: string): string | null {
  const visitKey = `${VISIT_PREFIX}${repoId}`;
  try {
    const kept = window.sessionStorage.getItem(visitKey);
    if (kept !== null) return readMarker(kept) == null ? null : kept;
  } catch {
    return readSeenMarker(repoId);
  }
  const marker = readSeenMarker(repoId);
  try {
    window.sessionStorage.setItem(visitKey, marker ?? "");
  } catch {
    /* blocked session storage: each mount reads the stored marker */
  }
  return marker;
}

/**
 * Keep what a rendered briefing's window showed as seen. Pass the window
 * (`until` and `cursor`); a bare `until` still works and keeps a time-only
 * marker. A marker never moves back: not to an older cursor (a stale tab
 * rendering late), and a time-only one not to an earlier time. A cursor
 * always replaces a time-only marker, and an equal cursor time with another
 * head is a rewritten history, which moves it, as does any cursor from a
 * window that says `history_reset`.
 */
export function keepSeenMarker(repoId: string, seen: SeenWindow | string | null | undefined): void {
  const win: SeenWindow = typeof seen === "string" || seen == null ? { until: seen } : seen;
  const until = win.until ?? null;
  if (parsed(until) == null) return;
  const cursor = win.cursor && cursorTime(win.cursor) != null ? win.cursor : null;
  const stored = readMarker(readSeenMarker(repoId));
  // Only a first visit's 7 or 30 day window may set a cursor. Once there is a
  // marker, a change indexed since it but merged before the window's start is
  // in no window shown, so only a `since` window moves it (a time-only marker
  // stays one until then).
  if (stored && cursor && win.kind && win.kind !== "since") return;
  if (!movesOn(stored, until as string, cursor, !!win.history_reset)) return;
  const value = cursor ? JSON.stringify({ at: until, cursor }) : (until as string);
  try {
    window.localStorage.setItem(key(repoId), value);
  } catch {
    /* blocked site data: the next visit starts from seven days again */
  }
}

/** Whether a marker for (`until`, `cursor`) replaces `stored` (see `keepSeenMarker`). */
function movesOn(stored: Marker | null, until: string, cursor: string | null, reset: boolean): boolean {
  if (!stored) return true;
  if (!cursor) return !stored.cursor && (parsed(stored.at) as number) < (parsed(until) as number);
  if (stored.cursor === cursor) return false;
  // After a rewrite the store can end earlier than the marker; the new
  // cursor is the baseline, or every visit would read as reset again.
  const was = cursorTime(stored.cursor);
  return reset || was == null || was <= (cursorTime(cursor) as number);
}

/**
 * Whether a briefing shown for `window` covers everything since the visit's
 * marker, so the marker may move: always for a first visit or a `since`
 * window, and for 7 or 30 days only when they reach back to a time-only
 * marker. A reader away for a month who looks at seven days has not seen the
 * rest; a cursor marker moves on a `since` window only.
 */
export function windowCoversVisit(
  visitMarker: string | null,
  window: { kind: string; since?: string | null },
): boolean {
  if (!visitMarker || window.kind === "since") return true;
  const m = readMarker(visitMarker);
  // A cursor counts what arrived since, merged when it may: a change indexed
  // since the visit but merged weeks ago is in no 7 or 30 day window.
  if (m?.cursor) return false;
  const start = parsed(window.since);
  const marker = parsed(m?.at);
  return start != null && marker != null && start <= marker;
}

/** The window a visit opens on: since the marker when there is one. */
export function defaultWindow(marker: string | null): BriefingWindowKind {
  return marker ? "since" : "7d";
}

/**
 * The `since` to ask for: the marker's time. With a cursor (`afterParam`) the
 * server picks the changes by the cursor and `since` is only the date shown.
 * A time-only marker asks from that time inclusive: the change already seen
 * may show again once, but a change merged in the same second never drops out.
 */
export function sinceParam(marker: string): string {
  const m = readMarker(marker);
  return new Date(parsed(m?.at) ?? 0).toISOString();
}

/** The marker's date to show ("since Dec 9"): its time, never the stored JSON. */
export function markerDate(marker: string | null): string | null {
  return marker ? (readMarker(marker)?.at ?? null) : null;
}

/** The cursor to send as `after`, or undefined for a time-only marker. */
export function afterParam(marker: string): string | undefined {
  return readMarker(marker)?.cursor ?? undefined;
}

/** What to ask a briefing for: null while a `since` window has no marker to start from. */
export function sinceQuery(
  kind: BriefingWindowKind,
  marker: string | null,
): { window: BriefingWindowKind; since?: string; after?: string } | null {
  if (kind !== "since") return { window: kind };
  if (!marker) return null;
  const after = afterParam(marker);
  return { window: kind, since: sinceParam(marker), ...(after ? { after } : {}) };
}
