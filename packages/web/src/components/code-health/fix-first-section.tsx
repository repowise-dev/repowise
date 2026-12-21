"use client";

/**
 * Fix first on the Code Health page: binds the shared {@link FixFirstList} to
 * web's `/api` client and `/repos/:id` routes. The queue arrives as core built
 * it; nothing here reorders, groups or recounts it. The list is the due
 * `queue`; the backlog (later items) is read only when it is opened.
 */

import { useCallback, useState } from "react";
import Link from "next/link";
import useSWR, { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import { FixFirstList } from "@repowise-dev/ui/health";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import type { FixFirstQueue, FixItem, FixScope } from "@repowise-dev/types/fix-first";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import { getFixFirst, getFixFirstItemPrompt, updateFindingStatus } from "@/lib/api/code-health";

/** Items the section lists. The server caps the route at 50. */
const LIMIT = 10;

export function fixPlanHref(repoId: string, item: FixItem): string | null {
  const planId = item.source.plan_ids[0];
  if (item.kind === "finding" && planId) {
    return `/repos/${repoId}/refactoring?plan=${encodeURIComponent(planId)}`;
  }
  const id = item.source.opportunity_id;
  if (!id) return null;
  const opp = encodeURIComponent(id);
  if (item.kind === "refactor") return `/repos/${repoId}/refactoring?opportunity=${opp}`;
  if (item.kind === "perf_fix") return `/repos/${repoId}/production?opportunity=${opp}`;
  return null;
}

export function FixFirstSection({ repoId }: { repoId: string }) {
  const t = useTranslations("views.codeHealth");
  const [scope, setScope] = useState<FixScope>("production");
  const key = `code-health-fix-first:${repoId}:${scope}`;
  const { data, error, isLoading, mutate } = useSWR<FixFirstQueue>(
    key,
    () => getFixFirst(repoId, { limit: LIMIT, scope, part: "queue" }),
    { revalidateOnFocus: false, keepPreviousData: true },
  );
  const [backlogOpen, setBacklogOpen] = useState(false);
  const { data: backlog } = useSWR<FixFirstQueue>(
    backlogOpen ? `${key}:backlog` : null,
    () => getFixFirst(repoId, { limit: LIMIT, scope, part: "backlog" }),
    { revalidateOnFocus: false, keepPreviousData: true },
  );
  const { mutate: mutateAll } = useSWRConfig();

  const onTriage = useCallback(
    async (item: FixItem, status: "acknowledged" | "resolved" | "false_positive") => {
      // A handful of ids per item; each is the existing per-finding PATCH.
      const writes = await Promise.allSettled(
        item.source.finding_ids.map((id) => updateFindingStatus(repoId, id, status)),
      );
      // The queue and every health view that counts findings re-read. No data
      // argument: passing one, `undefined` included, would blank each key
      // while it refetches. Whatever landed is re-read even if a write failed;
      // only a triage where every write failed skips it. An item with no
      // finding ids writes nothing and still re-reads.
      const failure = writes.find((w) => w.status === "rejected");
      if (!failure || writes.some((w) => w.status === "fulfilled")) {
        await mutateAll(
          (k) => typeof k === "string" && k.startsWith("code-health") && k.includes(repoId),
        );
      }
      if (failure) throw failure.reason;
    },
    [repoId, mutateAll],
  );

  const loadPrompt = useCallback(
    async (item: FixItem, flavor: AgentPromptFlavor) =>
      (await getFixFirstItemPrompt(repoId, item.id, { flavor, scope })).text,
    [repoId, scope],
  );

  const prefix = `/repos/${repoId}`;
  return (
    <FixFirstList
      queue={data}
      loading={isLoading}
      error={error}
      onRetry={() => void mutate()}
      scope={scope}
      onScopeChange={setScope}
      fileHref={(path) => fileEntityPath(prefix, path)}
      planHref={(item) => fixPlanHref(repoId, item)}
      onTriage={onTriage}
      loadPrompt={loadPrompt}
      LinkComponent={Link}
      title={t("fixFirstTitle")}
      part="queue"
      backlog={backlog}
      onBacklogOpen={() => setBacklogOpen(true)}
    />
  );
}
