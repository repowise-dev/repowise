"use client";

import { useEffect, useState } from "react";
import type { BriefingWindowKind } from "@/lib/api/changes";
import {
  defaultWindow,
  keepSeenMarker,
  readVisitMarker,
  windowCoversVisit,
  type SeenWindow,
} from "@/lib/since-marker";

/**
 * This visit's marker for `id` (a repository, or a workspace) and the window
 * shown, which opens on the marker when there is one. `marker` is undefined
 * until read: storage exists only in the browser.
 */
export function useSinceWindow(id: string) {
  const [marker, setMarker] = useState<string | null | undefined>(undefined);
  const [kind, setKind] = useState<BriefingWindowKind>("7d");
  useEffect(() => {
    const stored = readVisitMarker(id);
    setMarker(stored);
    setKind(defaultWindow(stored));
  }, [id]);
  return { marker, kind, setKind };
}

/** Counts a window as seen once it has rendered, and only if it reaches back to the visit's marker. */
export function useKeepSeen(
  id: string,
  marker: string | null | undefined,
  shown: (SeenWindow & { kind: string; since?: string | null }) | undefined,
) {
  useEffect(() => {
    if (shown && marker !== undefined && windowCoversVisit(marker, shown)) keepSeenMarker(id, shown);
  }, [id, marker, shown]);
}
