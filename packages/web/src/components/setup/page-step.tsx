"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { buildSetupAiPrompt } from "@repowise-dev/ui/health/ai-prompt-builder";
import {
  StepBand,
  stepsForView,
  useStepDismissal,
  type StepLabels,
} from "@repowise-dev/ui/setup/step-states";
import { useRepo } from "@/lib/hooks/use-repo";
import { useSetupData } from "./use-setup";

/** The pages that show a setup step, by view id, and their hidden-chip message. */
const HIDDEN_KEY = {
  "repo.tests": "hidden.tests",
  "repo.docs": "hidden.docs",
} as const;

export type StepView = keyof typeof HIDDEN_KEY;

/**
 * The first open setup step whose payoff lands on this page, as a band under
 * its header. Read from the Setup payload (the same rows `repowise next` and
 * the Setup page list); renders nothing once the step is done.
 */
export function PageStepBand({
  repoId,
  view,
  skip,
  className,
}: {
  repoId: string;
  view: StepView;
  /** Rules this page already asks for in its own words, so the band leaves them out. */
  skip?: readonly string[];
  className?: string;
}) {
  const t = useTranslations("setup.step");
  const { data } = useSetupData(repoId);
  const { repo } = useRepo(repoId);
  const step = useMemo(
    () => stepsForView(data?.setup?.actions, view).find((s) => !skip?.includes(s.rule)) ?? null,
    [data, view, skip],
  );
  const { dismissed, dismiss, restore } = useStepDismissal(repoId, step?.rule ?? "");
  if (!step) return null;

  const labels: StepLabels = {
    copyPrompt: t("copyPrompt"),
    copied: t("copied"),
    showCommand: t("showCommand"),
    hideCommand: t("hideCommand"),
    dismiss: t("dismiss"),
    restore: () => t(HIDDEN_KEY[view]),
    refresh: t("refresh"),
  };
  // The prompt the Setup page builds for a served step: core's title and payoff, and its command.
  const prompt = () =>
    buildSetupAiPrompt({
      repoName: repo?.name ?? repoId,
      title: step.title,
      state: step.impact,
      ...(step.command ? { command: step.command } : {}),
      verify: "status",
    });

  return (
    <StepBand
      step={step}
      prompt={prompt}
      labels={labels}
      dismissed={dismissed}
      onDismiss={dismiss}
      onRestore={restore}
      className={className}
    />
  );
}
