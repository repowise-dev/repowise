"use client";

import { useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { hostedNudgeDismissed } from "@repowise-dev/ui/shared/hosted-nudge";
import {
  StepBand,
  stepsForView,
  useStepDismissal,
  type StepLabels,
  type StepRow,
  type StepSecondary,
} from "@repowise-dev/ui/setup/step-states";
import { useRepo } from "@/lib/hooks/use-repo";
import { NUDGES, hostedLink, placeNudge, type Nudge, type NudgeId } from "@/lib/hosted";
import { HostedNudgeSlot, useNudgeId } from "@/components/hosted/hosted-nudge-slot";
import { useSetupData } from "./use-setup";

/** The pages that show a setup step, by view id, and their hidden-chip message. */
const HIDDEN_KEY = {
  "repo.tests": "hidden.tests",
  "repo.docs": "hidden.docs",
} as const;

export type StepView = keyof typeof HIDDEN_KEY;

const NO_SKIP: readonly string[] = [];
const NO_NUDGES: readonly NudgeId[] = [];

/**
 * The first open setup step whose payoff lands on this page, from the Setup
 * payload (the rows `repowise next` and the Setup page list); null once done.
 * `skip` names rules the page already asks for in its own words.
 */
export function usePageStep(
  repoId: string,
  view: StepView,
  skip: readonly string[] = NO_SKIP,
): StepRow | null {
  const { data } = useSetupData(repoId);
  return useMemo(
    () => stepsForView(data?.setup?.actions, view).find((s) => !skip.includes(s.rule)) ?? null,
    [data, view, skip],
  );
}

/** The band's quiet hosted link, unless this browser dismissed that tip. */
function useBandNudge(id: NudgeId | null): StepSecondary | undefined {
  const t = useTranslations("setup.step");
  // Read after mount, so SSR and the first client render agree.
  const [dismissed, setDismissed] = useState(true);
  useEffect(() => setDismissed(id ? hostedNudgeDismissed(id) : true), [id]);
  if (!id || dismissed) return undefined;
  const nudge: Nudge = NUDGES[id];
  const key = `hosted.${id}`;
  return {
    label: t.has(key) ? t(key) : nudge.text,
    href: nudge.href ?? hostedLink(nudge.surface, nudge.moment),
  };
}

/**
 * The page's setup step as a band under its header. A page with a hosted tip
 * passes its candidates here: the band is then the page's one tip, so the tip
 * folds into it as a quiet link (`placeNudge`) and stands as its own banner
 * only while no band shows.
 */
export function PageStepBand({
  repoId,
  view,
  skip,
  nudges = NO_NUDGES,
  className,
}: {
  repoId: string;
  view: StepView;
  /** Rules this page already asks for in its own words, so the band leaves them out. */
  skip?: readonly string[];
  /** The page's hosted tip candidates, most specific first (`pickNudge`). */
  nudges?: readonly (NudgeId | false | null | undefined)[];
  className?: string;
}) {
  const t = useTranslations("setup.step");
  const { repo } = useRepo(repoId);
  const step = usePageStep(repoId, view, skip);
  const { dismissed, dismiss, restore } = useStepDismissal(repoId, step?.rule ?? "");
  const placed = placeNudge(useNudgeId(nudges), step !== null && !dismissed);
  const secondary = useBandNudge(placed?.place === "band" ? placed.id : null);
  const banner =
    placed?.place === "banner" ? (
      <HostedNudgeSlot candidates={[placed.id]} repoId={repoId} className={className} />
    ) : null;
  if (!step) return banner;

  const labels: StepLabels = {
    copyPrompt: t("copyPrompt"),
    copied: t("copied"),
    showCommand: t("showCommand"),
    hideCommand: t("hideCommand"),
    dismiss: t("dismiss"),
    restore: () => t(HIDDEN_KEY[view]),
    refresh: t("refresh"),
  };
  // The prompt the Setup page builds for a served step: core's title and full
  // account (with any cost or ask-first warning), and its command.
  const prompt = () =>
    buildSetupAiPrompt({
      repoName: repo?.name ?? repoId,
      title: step.title,
      state: step.impact,
      ...(step.command ? { command: step.command } : {}),
      verify: "status",
    });

  return (
    <>
      <StepBand
        step={step}
        prompt={prompt}
        labels={labels}
        dismissed={dismissed}
        onDismiss={dismiss}
        onRestore={restore}
        secondary={secondary}
        className={className}
      />
      {banner}
    </>
  );
}
