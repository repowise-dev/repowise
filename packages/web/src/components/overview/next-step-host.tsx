"use client";

/**
 * Overview's next setup step, read from the ladder the Setup payload serves:
 * the agent step while core's onboarding step is still to connect one (asking
 * for a restart and a question once an agent is configured and has not
 * called), then the sync hook while the map rung has it open, then nothing.
 * The eyebrow carries the same count as Setup and the sidebar. Later rungs
 * sit on the figures they would fill.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { NextStepCard, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import { ladderFacts, ladderProgress, rungDone } from "@/components/setup/setup-rows";
import { useSetupData } from "@/components/setup/use-setup";

function useNextStepCopy(): NextStepCopy {
  const t = useTranslations("overview.nextStep");
  return useMemo(
    () => ({
      next: t("next"),
      stepOf: (step, total) => t("stepOf", { step, total }),
      progress: (done, total) => t("progress", { done, total }),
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
  const facts = data ? ladderFacts(data) : null;
  if (!data || !facts) return null;
  const agentConnected = data.setup?.onboarding_step?.stage === "connect_agent" ? false : rungDone(facts, 2);
  const syncOpen = (data.setup?.actions ?? []).some((a) => a.rule === "sync_hook_missing");
  const setup = `/repos/${repoId}/settings/setup`;
  return (
    <NextStepCard
      step={nextStep({ agentConnected, syncOpen })}
      agentWaiting={data.setup?.agent?.state === "configured"}
      syncOpen={syncOpen}
      agentConnected={agentConnected}
      progress={ladderProgress(facts)}
      // Setup's rows carry their ids as anchors.
      agentHref={`${setup}#agent`}
      syncHref={`${setup}#sync`}
      LinkComponent={Link}
      copy={copy}
    />
  );
}
