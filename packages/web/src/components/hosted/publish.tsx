"use client";

import { useSettingsCopy } from "@repowise-dev/ui/settings/settings-copy";

import { useEffect, useState } from "react";
import { Check, X } from "lucide-react";
import { SettingsRow } from "@repowise-dev/ui/settings";
import { useTranslations } from "next-intl";
import { Button } from "@repowise-dev/ui/ui/button";
import { CommandLine } from "@repowise-dev/ui/shared/command-line";
import { ConfirmDialog } from "@repowise-dev/ui/ui/confirm-dialog";
import { toFriendlyMessage } from "@repowise-dev/ui/lib/errors";
import { publishRepo, type PublishResult } from "@/lib/api/platform";
import { config } from "@/lib/config";
import { homeLink, hostedLink } from "@/lib/hosted";
import { useHideOnThisMachine, useOnboardingState } from "@/components/setup/use-setup";
import { useHostedIdentity } from "@/lib/hooks/use-hosted-identity";

/** Runs `repowise publish` for one repo through the local server, after the
 *  person confirms. The CLI owns the decision and every message; this only
 *  holds the request state and the confirmation. */
function usePublish(repoId: string) {
  const copy = useSettingsCopy();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<PublishResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setConfirming(false);
    setBusy(true);
    setError(null);
    try {
      setResult(await publishRepo(repoId));
    } catch (e) {
      setResult(null);
      setError(toFriendlyMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const confirmDialog = (
    <ConfirmDialog
      open={confirming}
      onOpenChange={setConfirming}
      title={copy("general.confirm", "Publish to repowise.dev?")}
      description={copy("general.confirmHint", "repowise.dev will index this repo from its GitHub remote. Only what's pushed to GitHub is used; nothing on this machine is uploaded.")}
      confirmLabel={copy("general.publish", "Publish")}
      onConfirm={run}
    />
  );

  return { busy, result, error, ask: () => setConfirming(true), confirmDialog };
}

function PublishOutcome({ result, error }: { result: PublishResult | null; error: string | null }) {
  if (error) {
    return (
      <p role="status" className="text-xs text-[var(--color-error)]">
        {error}
      </p>
    );
  }
  if (!result) return null;
  return (
    <div role="status" className="flex flex-col gap-1 text-xs text-[var(--color-text-secondary)]">
      <p className="text-[var(--color-text-primary)]">{result.message}</p>
      {result.url && (
        <a
          href={result.url}
          target="_blank"
          rel="noopener noreferrer"
          className="break-all text-[var(--color-accent-primary)] hover:underline"
        >
          {result.url}
        </a>
      )}
      {result.details.map((line) => (
        <p key={line} className="break-words text-[var(--color-text-tertiary)]">
          {line}
        </p>
      ))}
    </div>
  );
}

/** Signing in is a browser OAuth flow the CLI starts, so this is the command
 *  to copy, not a button that would only pretend to sign in. */
function SignInFirst() {
  const copy = useSettingsCopy();
  return (
  <div>
    <p className="text-sm font-medium text-[var(--color-text-primary)]">{copy("general.signIn", "Sign in to publish")}</p>
    <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)]">
      {copy("general.login", "Run this in a terminal where the repowise server runs. It opens a browser to sign in.")}
    </p>
    <CommandLine command="repowise login" />
  </div>
  );
}

/** The "Publish to repowise.dev" button with its result, for a repo page. */
export function PublishPanel({ repoId }: { repoId: string }) {
  const copy = useSettingsCopy();
  const { identity } = useHostedIdentity();
  const { busy, result, error, ask, confirmDialog } = usePublish(repoId);
  // A server without the endpoint answers nothing; no button beats a broken one.
  if (!identity) return null;

  return (
    <div className="flex flex-col gap-3">
      {identity.signed_in ? (
        <div>
          <Button size="sm" onClick={ask} disabled={busy}>
            {busy ? copy("general.publishing", "Publishing…") : copy("general.publishTitle", "Publish to repowise.dev")}
          </Button>
        </div>
      ) : (
        <SignInFirst />
      )}
      <PublishOutcome result={result} error={error} />
      <p className="text-xs text-[var(--color-text-tertiary)]">
        {/* True on every plan: the panel doesn't know which one this account has. */}
        {copy("general.plan", "Only what's pushed to GitHub is published. On a free account, public repos are free (up to 2). Private repos and more repos need Pro, free for 10 days, card required.")}
      </p>
      {confirmDialog}
    </div>
  );
}

/** Publishing as one row of repo settings' General group. */
export function PublishRow({ repoId }: { repoId: string }) {
  const t = useTranslations("views.repoSettings");
  const { identity } = useHostedIdentity();
  // A server without the endpoint answers nothing; no row beats a broken one.
  if (!identity) return null;
  return (
    <SettingsRow label={t("publishTitle")} hint={t("publishDescription")}>
      <PublishPanel repoId={repoId} />
    </SettingsRow>
  );
}

/** What hosted adds, the same four lines the Setup page's hosted card lists. */
const HOSTED_ITEMS = ["push", "reviews", "dashboard", "webApps"] as const;
const OVERVIEW_SURFACE = "overview_publish";

/** The panel as a repo overview card: what publishing gets you, then the one
 *  action. Unlike repo settings, the overview is not where someone goes to
 *  publish, so it follows the tips switches. */
export function PublishOverviewSection({ repoId }: { repoId: string }) {
  const t = useTranslations("setup.hosted");
  const { identity } = useHostedIdentity();
  const { busy, result, error, ask, confirmDialog } = usePublish(repoId);
  // One "hide hosted" choice: the X here and on the Setup page's hosted card
  // write the same flag, so hiding either hides both.
  const { data: onboarding } = useOnboardingState();
  const { hide, hiddenNow } = useHideOnThisMachine();
  // Off until read after mount, so SSR and the first client render agree.
  const [tipsShown, setTipsShown] = useState(false);
  useEffect(() => setTipsShown(!config.getHostedTipsHidden()), []);
  if (!identity?.hints_enabled || !tipsShown) return null;
  if (onboarding?.hosted_card_hidden || hiddenNow.has("hosted_card_hidden")) return null;

  return (
    <section
      aria-labelledby="publish-overview-title"
      className="rounded-[10px] border border-[var(--color-border-default)] px-4 py-4 sm:px-5"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-[var(--color-text-tertiary)]">
          {t("eyebrow")}
        </span>
        <button
          type="button"
          onClick={() => void hide("hosted_card_hidden")}
          aria-label={t("hide")}
          title={t("hide")}
          className="-m-1.5 rounded p-1.5 text-[var(--color-text-tertiary)] transition-colors hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <h2
        id="publish-overview-title"
        className="mt-1 text-[15px] font-semibold text-[var(--color-text-primary)]"
      >
        Put this repo on repowise.dev
      </h2>
      <p className="text-xs text-[var(--color-text-secondary)]">
        Indexed from its GitHub remote. Nothing on this machine is uploaded.
      </p>
      <ul className="my-3 grid grid-cols-1 gap-x-6 gap-y-1.5 text-xs text-[var(--color-text-secondary)] sm:grid-cols-2">
        {HOSTED_ITEMS.map((item) => (
          <li key={item} className="flex items-center gap-2">
            <Check aria-hidden className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-tertiary)]" />
            {t(`items.${item}`)}
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {identity.signed_in ? (
          <Button size="sm" onClick={ask} disabled={busy}>
            {busy ? "Publishing…" : "Publish to repowise.dev"}
          </Button>
        ) : (
          <Button asChild size="sm">
            <a href={homeLink(OVERVIEW_SURFACE)} target="_blank" rel="noopener noreferrer">
              {t("start")}
            </a>
          </Button>
        )}
        <a
          href={hostedLink(OVERVIEW_SURFACE)}
          target="_blank"
          rel="noopener noreferrer"
          className="text-xs font-medium text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] hover:decoration-[var(--color-text-primary)]"
        >
          {t("see")}
        </a>
      </div>
      <div className="mt-2">
        <PublishOutcome result={result} error={error} />
      </div>
      {confirmDialog}
    </section>
  );
}

/** A tip's free next step on a repo page: the same publish, confirmed first. */
export function PublishItFree({ repoId }: { repoId: string }) {
  const { busy, result, error, ask, confirmDialog } = usePublish(repoId);
  return (
    <span className="flex flex-col gap-1">
      <button
        type="button"
        onClick={ask}
        disabled={busy}
        className="self-start font-medium text-[var(--color-accent-primary)] hover:underline disabled:opacity-60"
      >
        {busy ? "Publishing…" : "Publish it free"}
      </button>
      <PublishOutcome result={result} error={error} />
      {confirmDialog}
    </span>
  );
}
