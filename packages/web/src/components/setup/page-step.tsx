"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import { hostedNudgeDismissed } from "@repowise-dev/ui/shared/hosted-nudge";
import {
  StepBand,
  stepsForView,
  useStepDismissal,
  type StepLabels,
  type StepAction,
  type StepRow,
  type StepSecondary,
} from "@repowise-dev/ui/setup/step-states";
import { useRepo } from "@/lib/hooks/use-repo";
import { NUDGES, hostedLink, placeNudge, type Nudge, type NudgeId } from "@/lib/hosted";
import { HostedNudgeSlot, useNudgeId } from "@/components/hosted/hosted-nudge-slot";
import { useSetupData } from "./use-setup";
import { pluginPrompt } from "./setup-rows";

/** The pages that show a setup step, by view id, and their hidden-chip message. */
const HIDDEN_KEY = {
  "repo.tests": "hidden.tests",
  "repo.docs": "hidden.docs",
  "repo.production": "hidden.production",
  "repo.commits": "hidden.commits",
} as const;

export type StepView = keyof typeof HIDDEN_KEY;

const NO_NUDGES: readonly NudgeId[] = [];

/**
 * The first open setup step whose payoff lands on this page, from the Setup
 * payload (the rows `repowise next` and the Setup page list); null once done.
 * `settled` is false until the payload is read (or failed).
 */
function usePageStep(repoId: string, view: StepView): { step: StepRow | null; settled: boolean } {
  const { data, error } = useSetupData(repoId);
  const step = useMemo(() => stepsForView(data?.setup?.actions, view)[0] ?? null, [data, view]);
  return { step, settled: data !== undefined || error !== undefined };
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

export interface PageStepOptions {
  repoId: string;
  view: StepView;
  /** The page's hosted tip candidates, most specific first (`pickNudge`). */
  nudges?: readonly (NudgeId | false | null | undefined)[];
  /** The page's own way to take a step in place, by rule: it moves into the
   *  band, and the page hides its own control while the band is up. */
  actions?: Partial<Record<string, StepAction>>;
  /** The page has its own ask for this view's payoff, in its own words, that
   *  stands in while no step is served (a setup payload with nothing open
   *  here). While it is up (`ownAskUp`) the hosted tip folds into it as
   *  `tipLink` rather than standing as a banner beside it. */
  ownAsk?: boolean;
  className?: string;
}

export interface PageStep {
  /** The open step, shown or hidden to its chip; null when none is open. */
  step: StepRow | null;
  /** The band itself is up (a step is open and not hidden): the page then
   *  leaves out its own ask for the same step. */
  shown: boolean;
  /** The Setup payload is read, so `shown` is final. */
  settled: boolean;
  /** The page's own ask is up: asked for (`ownAsk`), read, and no step open. */
  ownAskUp: boolean;
  /** The hosted tip as a quiet link, for the page's own ask to carry. */
  tipLink: StepSecondary | undefined;
  /** The band (or its chip), plus the page's hosted tip as its own banner
   *  while no band is up. */
  element: ReactNode;
}

/**
 * The page's setup step as a band under its header, and whether it is up, so
 * the page says each thing once. A page with a hosted tip passes its
 * candidates here: the band is then the page's one tip, so the tip folds into
 * it as a quiet link (`placeNudge`) and stands as its own banner only while no
 * band is up.
 */
export function usePageStepBand({
  repoId,
  view,
  nudges = NO_NUDGES,
  actions,
  ownAsk = false,
  className,
}: PageStepOptions): PageStep {
  const t = useTranslations("setup.step");
  const { repo } = useRepo(repoId);
  const { step, settled } = usePageStep(repoId, view);
  // Plugin rows land on Production and on Commits: hiding one page's band
  // leaves the other's up. Every other rule lands on one page, keyed by rule alone.
  const dismissKey = step?.rule === "plugin_suggested" ? `${step.rule}.${view}` : (step?.rule ?? "");
  const { dismissed, dismiss, restore } = useStepDismissal(repoId, dismissKey);
  const shown = step !== null && !dismissed;
  const ownAskUp = ownAsk && settled && step === null;
  const placed = placeNudge(useNudgeId(nudges), shown || ownAskUp);
  const secondary = useBandNudge(placed?.place === "band" ? placed.id : null);
  const banner =
    placed?.place === "banner" ? (
      <HostedNudgeSlot candidates={[placed.id]} repoId={repoId} className={className} />
    ) : null;
  const tipLink = ownAskUp ? secondary : undefined;
  if (!step) return { step, shown, settled, ownAskUp, tipLink, element: banner };

  const labels: StepLabels = {
    copyPrompt: t("copyPrompt"),
    copied: t("copied"),
    showCommand: t("showCommand"),
    hideCommand: t("hideCommand"),
    dismiss: t("dismiss"),
    restore: () => t(HIDDEN_KEY[view]),
    refresh: t("refresh"),
    fillNote: t("fillNote", { placeholder: "<value>" }),
  };
  const prompt = () => stepPrompt(repo?.name ?? repoId, step);

  const element = (
    <>
      <StepBand
        step={step}
        prompt={prompt}
        labels={labels}
        dismissed={dismissed}
        onDismiss={dismiss}
        onRestore={restore}
        action={actions?.[step.rule]}
        secondary={secondary}
        className={className}
      />
      {banner}
    </>
  );
  return { step, shown, settled, ownAskUp, tipLink, element };
}

/**
 * The prompt the Setup page builds for a served step: core's title and full
 * account (with any cost or ask-first warning), and its command. A plugin
 * step carries its whole ordered step list, the secret left to the person,
 * word for word the Setup row's prompt.
 */
export function stepPrompt(repoName: string, step: StepRow): string {
  if (step.rule === "plugin_suggested" && step.commands?.length) {
    return buildSetupAiPrompt(pluginPrompt(repoName, step, step.commands).prompt);
  }
  return buildSetupAiPrompt({
    repoName,
    title: step.title,
    state: step.impact,
    ...(step.command ? { command: step.command } : {}),
    verify: "status",
  });
}

/** {@link usePageStepBand}'s element, for a page that needs nothing else from it. */
export function PageStepBand(props: PageStepOptions) {
  return usePageStepBand(props).element;
}
