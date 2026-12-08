"use client";

/**
 * Overview's next setup step, read from the setup ladder Setup and
 * `repowise next` share (`ladderPosition`): the agent step until the agent
 * rung is done (asking for a restart and a question once an agent is
 * connected and has not called), then sync while the hook is off, then
 * nothing. Optional steps sit on the figures they would fill.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { NextStepCard, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import { ladderPosition } from "@/components/setup/setup-rows";
import { useSetupData } from "@/components/setup/use-setup";

function useNextStepCopy(): NextStepCopy {
  const t = useTranslations("overview.nextStep");
  return useMemo(
    () => ({
      next: t("next"),
      stepOf: (step, total) => t("stepOf", { step, total }),
      agentTitle: t("agentTitle"),
      agentBody: t("agentBody"),
      agentAction: t("agentAction"),
      agentWaitingTitle: t("agentWaitingTitle"),
      agentWaitingBody: t("agentWaitingBody"),
      agentWaitingAction: t("agentWaitingAction"),
      agentThen: t("agentThen"),
      syncTitle: t("syncTitle"),
      syncBody: t("syncBody"),
      syncAction: t("syncAction"),
    }),
    [t],
  );
}

export function NextStepHost({ repoId }: { repoId: string }) {
  const copy = useNextStepCopy();
  const { data } = useSetupData(repoId);
  // Until Setup answers, the card waits rather than offering a step that may be done.
  if (!data) return null;
  const { agentDone, agentWaiting, syncOpen } = ladderPosition(data);
  const setup = `/repos/${repoId}/settings/setup`;
  return (
    <NextStepCard
      step={nextStep({ agentConnected: agentDone, syncOpen })}
      agentWaiting={agentWaiting}
      syncOpen={syncOpen}
      agentConnected={agentDone}
      // Setup's rows carry their ids as anchors.
      agentHref={`${setup}#agent`}
      syncHref={`${setup}#sync`}
      LinkComponent={Link}
      copy={copy}
    />
  );
}
