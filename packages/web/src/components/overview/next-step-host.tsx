"use client";

/**
 * Overview's next setup step, from what Setup already reads: an agent counts
 * as connected once Setup lists one as registered for this repo or the index
 * has served a call, and the docs step applies while under half the pages
 * have model-written prose. The model sheet shows the cost before it runs.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { NextStepCard, docsWanted, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";
import { useSetupData } from "@/components/setup/use-setup";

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
  const { data } = useSetupData(repoId);
  const upgrade = useModelUpgrade(repoId, { onGenerated: () => router.refresh() });
  // Until Setup answers, the card waits rather than offering a step that may be done.
  if (!data) return null;
  const agentConnected = data.agents_available
    ? Boolean(data.agents?.some((a) => a.connected) || data.calls.first_call_at)
    : data.calls.first_call_at
      ? true
      : null;
  const wantDocs = docsWanted(pages, prosePages);
  return (
    <>
      <NextStepCard
        step={nextStep({ agentConnected, docsWanted: wantDocs })}
        docsNext={wantDocs}
        agentConnected={agentConnected}
        pagesFromIndex={Math.max(0, pages - (prosePages ?? 0))}
        agent={{ href: `/repos/${repoId}/settings/setup` }}
        onWriteDocs={upgrade.openSheet}
        LinkComponent={Link}
        copy={copy}
      />
      {upgrade.sheet}
    </>
  );
}
