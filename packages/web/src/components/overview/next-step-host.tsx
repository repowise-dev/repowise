"use client";

/**
 * Overview's next setup step, from what Setup already reads: an agent counts
 * as connected once Setup lists one as registered for this repo or the index
 * has served a call, and the docs step applies while under half the pages
 * have model-written prose and sync is on, as the setup ladder orders them.
 * The model sheet shows the cost before it runs.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { NextStepCard, docsWanted, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";
import { useSetupData } from "@/components/setup/use-setup";
import type { SetupResponse } from "@/lib/api/setup";

function useNextStepCopy(): NextStepCopy {
  const t = useTranslations("overview.nextStep");
  return useMemo(
    () => ({
      next: t("next"),
      stepOf: (step, total) => t("stepOf", { step, total }),
      agentConnected: t("agentConnected"),
      agentTitle: t("agentTitle"),
      agentBody: t("agentBody"),
      agentAction: t("agentAction"),
      agentThen: t("agentThen"),
      docsTitle: t("docsTitle"),
      docsBody: (pages) => t("docsBody", { pages }),
      docsAction: t("docsAction"),
    }),
    [t],
  );
}

/** Connected when Setup lists an agent registered for this repo or the index served a call; null when unknown. */
function agentState(data: SetupResponse): boolean | null {
  if (data.calls.first_call_at) return true;
  return data.agents_available ? Boolean(data.agents?.some((a) => a.connected)) : null;
}

export function NextStepHost({
  repoId,
  pages,
  prosePages,
}: {
  repoId: string;
  pages: number;
  prosePages: number | null | undefined;
}) {
  const copy = useNextStepCopy();
  const router = useRouter();
  const { data, error } = useSetupData(repoId);
  const upgrade = useModelUpgrade(repoId, { onGenerated: () => router.refresh() });
  // Until Setup answers, the card waits rather than offering a step that may be done.
  if (!data && !error) return null;
  const agentConnected = data ? agentState(data) : null;
  // The setup ladder puts sync before docs (core `onboarding_step`): while the
  // post-commit hook is off, Do next opens with it and the card offers no docs step.
  const wantDocs = docsWanted(pages, prosePages) && data?.sync.installed !== false;
  return (
    <>
      <NextStepCard
        step={nextStep({ agentConnected, docsWanted: wantDocs })}
        docsNext={wantDocs}
        agentConnected={agentConnected}
        pagesFromIndex={Math.max(0, pages - (prosePages ?? 0))}
        agentHref={`/repos/${repoId}/settings/setup`}
        onWriteDocs={upgrade.openSheet}
        LinkComponent={Link}
        copy={copy}
      />
      {upgrade.sheet}
    </>
  );
}
