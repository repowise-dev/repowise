"use client";

/**
 * Overview's next setup step, read from the ladder the Setup payload serves:
 * the agent step while core's onboarding step is still to connect one (asking
 * for a restart and a question once an agent is configured and has not
 * called), then the sync hook while the map rung has it open, then nothing.
 * The eyebrow carries the same count as Setup and the sidebar. Later rungs
 * sit on the figures they would fill.
 *
 * A cold Setup read takes seconds, so the page passes what its own actions
 * read already knows (`first`): the card is in the first paint or absent from
 * it, and nothing under it moves when Setup answers.
 */

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import type { ActionsSetup } from "@repowise-dev/types/actions";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { firstPrompts } from "@repowise-dev/ui/onboarding/first-prompts";
import { NextStepCard, nextStep, type NextStepCopy } from "@repowise-dev/ui/overview";
import type { SetupResponse } from "@/lib/api/setup";
import {
  connectAgentPrompt,
  ladderFacts,
  ladderProgress,
  rungDone,
  syncStepOpen,
  type LadderFacts,
} from "@/components/setup/setup-rows";
import { useSetupData } from "@/components/setup/use-setup";

function useNextStepCopy(): NextStepCopy {
  const t = useTranslations("overview.nextStep");
  const tAgent = useTranslations("welcome.agent");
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
      copyPrompt: tAgent("copyPrompt"),
      copied: tAgent("copied"),
      copyFailed: tAgent("copyFailed"),
      syncTitle: t("syncTitle"),
      syncBody: t("syncBody"),
      syncAction: t("syncAction"),
    }),
    [t, tAgent],
  );
}

/** What the page's actions read says about setup, before the Setup payload is in. */
export interface FirstSetup {
  setup: ActionsSetup;
  /** The sync step is on the actions list. */
  syncOpen: boolean;
  indexUpToDate: boolean;
}

interface StepFacts {
  ladder: LadderFacts | null;
  /** Null when neither read can tell. */
  agentConnected: boolean | null;
  agentWaiting: boolean;
  syncOpen: boolean;
}

function factsFromSetup(data: SetupResponse): StepFacts {
  const ladder = ladderFacts(data);
  // With the steps unreadable, the calls and the hook still say what is done.
  const called = ladder ? rungDone(ladder, 2) : data.calls.first_call_at ? true : data.calls_available ? false : null;
  const { setup } = data;
  return {
    ladder,
    // The steps are the list the page read, so both reads choose the same step.
    agentConnected: setup?.agent ? setup.agent.state === "called" : called,
    agentWaiting: setup?.agent?.state === "configured",
    syncOpen: setup ? syncStepOpen(setup.actions ?? []) : data.sync.installed === false,
  };
}

function factsFromActions({ setup, syncOpen, indexUpToDate }: FirstSetup): StepFacts {
  const called = setup.agent
    ? setup.agent.state === "called"
    : setup.agent_calls == null
      ? null
      : setup.agent_calls > 0;
  return {
    ladder: {
      indexUpToDate,
      agentCalled: called,
      rungsDone: setup.rungs_done ?? [],
      rungsOpen: setup.rungs_open ?? [],
    },
    agentConnected: called,
    agentWaiting: setup.agent?.state === "configured",
    syncOpen,
  };
}

export function NextStepHost({
  repoId,
  repoName,
  hotspotPath = null,
  first = null,
}: {
  repoId: string;
  repoName: string;
  /** The busiest file, for the question a connected agent is asked first. */
  hotspotPath?: string | null;
  first?: FirstSetup | null;
}) {
  const copy = useNextStepCopy();
  const { data } = useSetupData(repoId);
  const facts = data ? factsFromSetup(data) : first && factsFromActions(first);
  // With neither read, the card waits rather than offering a step that may be done.
  if (!facts) return null;
  const { ladder, agentConnected, agentWaiting, syncOpen } = facts;
  const setup = `/repos/${repoId}/settings/setup`;
  // A connected agent is asked its first question; otherwise the prompt connects one.
  const agentPrompt = () =>
    agentWaiting
      ? firstPrompts(repoName, { hotspot: hotspotPath })[hotspotPath ? 1 : 0]!
      : buildSetupAiPrompt(connectAgentPrompt(data?.agents_available ? (data.agents ?? []) : null, repoName));
  return (
    <NextStepCard
      step={nextStep({ agentConnected, syncOpen })}
      agentWaiting={agentWaiting}
      syncOpen={syncOpen}
      agentConnected={agentConnected}
      progress={ladder ? ladderProgress(ladder) : undefined}
      // Setup's rows carry their ids as anchors.
      agentHref={`${setup}#agent`}
      agentPrompt={agentPrompt}
      syncHref={`${setup}#sync`}
      LinkComponent={Link}
      copy={copy}
    />
  );
}
