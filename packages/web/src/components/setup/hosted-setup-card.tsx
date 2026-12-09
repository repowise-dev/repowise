"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { X } from "lucide-react";
import { config } from "@/lib/config";
import { hostedLink } from "@/lib/hosted";
import type { OnboardingState } from "@/lib/api/setup";
import { useHideOnThisMachine } from "./use-setup";

/** `src=local_web_setup_card` on the link. */
export const HOSTED_CARD_SURFACE = "setup_card";

/**
 * Shown unless tips are off (`repowise config hints off`, `REPOWISE_NO_HINTS`,
 * `DO_NOT_TRACK`, or this browser's tips switch), the person is signed in, or
 * it was hidden on this machine.
 */
export function hostedCardVisible(onboarding: OnboardingState, tipsHiddenHere: boolean): boolean {
  return (
    onboarding.hints_enabled &&
    !onboarding.signed_in &&
    !onboarding.hosted_card_hidden &&
    !tipsHiddenHere
  );
}

/**
 * The team rung, which hosted repowise runs: one quiet line under the
 * running system, never above the steps a person takes here.
 */
export function HostedTeamLine({ onboarding }: { onboarding: OnboardingState }) {
  const t = useTranslations("setup.hosted");
  const { hide, hiddenNow } = useHideOnThisMachine();
  // Off until read after mount, so SSR and the first client render agree.
  const [tipsHiddenHere, setTipsHiddenHere] = useState(true);
  useEffect(() => setTipsHiddenHere(config.getHostedTipsHidden()), []);

  if (hiddenNow.has("hosted_card_hidden") || !hostedCardVisible(onboarding, tipsHiddenHere)) {
    return null;
  }
  return (
    <section aria-label={t("title")} className="mt-6 flex items-start justify-between gap-3 border-t border-[var(--color-border-default)] pt-3">
      <p className="min-w-0 text-xs text-[var(--color-text-secondary)]">
        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--color-text-tertiary)]">{t("title")}</span>{" "}
        {t("lede")}{" "}
        <a
          href={hostedLink(HOSTED_CARD_SURFACE)}
          target="_blank"
          rel="noopener noreferrer"
          className="font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] hover:decoration-[var(--color-text-primary)]"
        >
          {t("see")}
        </a>
      </p>
      <button
        type="button"
        onClick={() => void hide("hosted_card_hidden")}
        aria-label={t("hide")}
        title={t("hide")}
        className="-m-1.5 shrink-0 rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </section>
  );
}
