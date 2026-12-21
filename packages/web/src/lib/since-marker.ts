/**
 * Where a reader last looked at a repository's changes, kept in this browser.
 *
 * The local app has no accounts, so the "since you looked" marker lives in
 * localStorage, one per repository: the merge time of the newest change the
 * briefing has shown. "Since last visit" then means changes merged after it.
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

/** The stored marker (an ISO time), or null on a first visit or unreadable storage. */
export function readSeenMarker(repoId: string): string | null {
  try {
    const value = window.localStorage.getItem(key(repoId));
    return parsed(value) == null ? null : value;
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
    if (kept !== null) return parsed(kept) == null ? null : kept;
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

/** Store `until` as seen, unless the stored marker is already at or past it. */
export function keepSeenMarker(repoId: string, until: string | null | undefined): void {
  const next = parsed(until);
  if (next == null) return;
  const stored = parsed(readSeenMarker(repoId));
  if (stored != null && stored >= next) return;
  try {
    window.localStorage.setItem(key(repoId), until as string);
  } catch {
    /* blocked site data: the next visit starts from seven days again */
  }
}

/**
 * Whether a briefing shown for `window` covers everything since the visit's
 * marker, so the marker may move: always for a first visit or a `since`
 * window, and for 7 or 30 days only when they reach back to the marker. A
 * reader away for a month who looks at seven days has not seen the rest.
 */
export function windowCoversVisit(
  visitMarker: string | null,
  window: { kind: string; since?: string | null },
): boolean {
  if (!visitMarker || window.kind === "since") return true;
  const start = parsed(window.since);
  const marker = parsed(visitMarker);
  return start != null && marker != null && start <= marker;
}

/** The window a visit opens on: since the marker when there is one. */
export function defaultWindow(marker: string | null): BriefingWindowKind {
  return marker ? "since" : "7d";
}

/**
 * The `since` to ask for: one second after the marker. The server's window
 * includes its start, and merge times are whole seconds (git's resolution),
 * so this leaves out exactly the change the reader already saw.
 */
export function sinceParam(marker: string): string {
  return new Date((parsed(marker) ?? 0) + 1000).toISOString();
}
