"use client";

import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import type { BriefingWindowKind } from "@/lib/api/changes";
import { getWorkspaceBriefing } from "@/lib/api/workspace";
import { usePolledBriefing } from "@/lib/hooks/use-polled-briefing";
import { sinceQuery } from "@/lib/since-marker";

const isWriting = (b: WorkspaceBriefingResponse | undefined) => b?.prose_status === "writing";

/**
 * What a workspace's repositories are together and what changed in one window.
 * `marker` is undefined until it has been read, which waits.
 */
export function useWorkspaceBriefing(
  kind: BriefingWindowKind,
  marker: string | null | undefined,
  fallback?: WorkspaceBriefingResponse,
) {
  const query = marker === undefined ? null : sinceQuery(kind, marker);
  return usePolledBriefing<WorkspaceBriefingResponse>(
    query ? `workspace-briefing:${kind}:${query.since ?? ""}:${query.after ?? ""}` : null,
    () => getWorkspaceBriefing(query!),
    isWriting,
    fallback,
  );
}
