"use client";

/**
 * Overview's next setup step, read from the setup ladder Setup and
 * `repowise next` share (`ladderPosition`): the agent step until the agent
 * rung is done, then docs while that rung is the next open one. The model
 * sheet shows the cost before it runs.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { NextStepCard, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";
import { ladderPosition } from "@/components/setup/setup-rows";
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
  const { data, error } = useSetupData(repoId);
  const upgrade = useModelUpgrade(repoId, { onGenerated: () => router.refresh() });
  // Until Setup answers, the card waits rather than offering a step that may be done.
  if (!data && !error) return null;
  const { agentDone: agentConnected, docsNext } = data
    ? ladderPosition(data)
    : { agentDone: null, docsNext: false };
  return (
    <>
      <NextStepCard
        step={nextStep({ agentConnected, docsNext })}
        docsNext={docsNext}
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
