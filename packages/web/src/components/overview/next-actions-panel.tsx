"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useTransition } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import type { ActionHorizonKey, ActionsResponse, NextAction } from "@repowise-dev/types/actions";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import { NextActions } from "@repowise-dev/ui/overview/next-actions";
import { actionHref, OverviewSection, type NextActionsCopy } from "@repowise-dev/ui/overview";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import { getActionPrompt, getActions, setActionState } from "@/lib/api/actions";
import { setupKey } from "@/components/setup/use-setup";
import { INLINE_LINK } from "@repowise-dev/ui/shared/link-styles";

/** The list's own words in the active locale. The actions' text is the server's. */
export function useNextActionsCopy(): NextActionsCopy {
  const t = useTranslations("overview.next");
  const tSeverity = useTranslations("overview.attention.severity");
  return useMemo(
    () => ({
      title: t("title"),
      titleCount: (count, setup) => t("titleCount", { count, setup }),
      timeFrame: t("timeFrame"),
      week: t("week"),
      weekHint: t("weekHint"),
      quarter: t("quarter"),
      quarterHint: t("quarterHint"),
      tier: (tier) => (t.has(`tier.${tier}`) ? t(`tier.${tier}`) : tier),
      allAnswered: t("allAnswered"),
      showFewer: t("showFewer"),
      showAll: (count) => t("showAll", { count }),
      listing: (shown, total) => t("listing", { shown, total }),
      answered: (count) => t("answered", { count }),
      notChecked: (checks) => t("notChecked", { checks }),
      emptyChecks: (count) => t("emptyChecks", { count }),
      emptyComplete: (checks) => t("emptyComplete", { checks }),
      emptyPartial: (checks, missing) => t("emptyPartial", { checks, missing }),
      emptySetup: (checks, steps) => t("emptySetup", { checks, steps }),
      emptyUnchecked: t("emptyUnchecked"),
      openSetup: t("openSetup"),
      undo: t("undo"),
      undoFailed: t("undoFailed"),
      saveFailed: t("saveFailed"),
      openDetails: t("openDetails"),
      markDone: t("markDone"),
      markedDone: t("markedDone"),
      snooze: t("snooze"),
      snoozed: t("snoozed"),
      dismiss: t("dismiss"),
      dismissed: t("dismissed"),
      effort: (effort) => t(`effort.${effort}`),
      worthCheck: t("worthCheck"),
      inferred: t("inferred"),
      openRow: (title) => t("openRow", { title }),
      moreFor: (title) => t("moreFor", { title }),
      // Same words as the attention rows' severity.
      severity: (severity) => tSeverity(severity),
    }),
    [t, tSeverity],
  );
}

/** Rows "Do next" shows before "Show all": the top three, each with its prompt. */
const TOP = 3;

/** The section's anchor: the workspace's "All N in <repo>" links land here. */
export const DO_NEXT_ID = "do-next";

/**
 * The local app's binding for "Do next", the Overview's one work list: its
 * routes and its write path. The list itself is the shared component; its
 * words come from `overview.next`. Open, top three first; with no work in
 * either time frame it says so in one line, naming any check that did not run.
 * `horizon` and `expanded` come from a deep link (`?horizon=quarter&actions=all`).
 */
export function NextActionsPanel({
  repoId,
  data,
  horizon,
  expanded,
}: {
  repoId: string;
  data: ActionsResponse;
  horizon?: ActionHorizonKey | undefined;
  expanded?: boolean | undefined;
}) {
  // The server-rendered view seeds the key; after an answer, revalidating it
  // re-reads the list so the sentence and counts say what is left. SWR keeps
  // only the latest response and keeps the last good view when a read fails.
  const key = `actions:${repoId}`;
  const { data: view, mutate } = useSWR(key, () => getActions(repoId), {
    fallbackData: data,
    revalidateOnMount: false,
    revalidateOnFocus: false,
  });
  // A newer server render (navigation, refresh) replaces whatever was cached.
  useEffect(() => {
    void mutate(data, { revalidate: false });
  }, [data, mutate]);
  const { mutate: mutateGlobal } = useSWRConfig();
  const base = `/repos/${repoId}`;
  const copy = useNextActionsCopy();
  const tNext = useTranslations("overview.next");
  const loadPrompt = useCallback(
    async (action: NextAction, flavor: AgentPromptFlavor) =>
      (await getActionPrompt(repoId, action.id, { flavor })).text,
    [repoId],
  );
  return (
    <NextActions
      data={view ?? data}
      preview={TOP}
      emptyLine=""
      setupHref={`${base}/settings/setup`}
      id={DO_NEXT_ID}
      initialHorizon={horizon}
      initialExpanded={expanded}
      copy={copy}
      unavailableHint={tNext.rich("runUpdate", {
        code: (chunks) => <code className="font-mono text-[0.85em]">{chunks}</code>,
      })}
      loadPrompt={loadPrompt}
      LinkComponent={Link}
      hrefFor={(action) => actionHref(action, base, { performancePath: "production" })}
      fileHref={(path) => fileEntityPath(base, path)}
      onSetState={async (action, state) => {
        await setActionState(repoId, action.id, {
          state,
          fingerprint: action.fingerprint,
        });
        void mutate();
        // A setup step answered here leaves Setup and its page band too.
        if (action.tier === "improve_signal") void mutateGlobal(setupKey(repoId));
      }}
    />
  );
}

/**
 * "Do next" when the actions read failed (not a server that predates them,
 * which keeps the attention areas): says so and offers a retry, rather than
 * leaving a silent gap or a list that reads as clean.
 */
export function NextActionsUnavailable() {
  const t = useTranslations("overview.next");
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  return (
    <OverviewSection title={t("title")} id={DO_NEXT_ID}>
      <p className="m-0 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm text-[var(--color-text-secondary)]">
        {t("unavailable")}
        <button
          type="button"
          disabled={pending}
          onClick={() => startTransition(() => router.refresh())}
          className={`rounded-sm text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] disabled:opacity-60 ${INLINE_LINK}`}
        >
          {t("retry")}
        </button>
      </p>
    </OverviewSection>
  );
}
