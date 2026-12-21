"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { useSWRConfig } from "swr";
import { createRepo, preflightIndex, startIndexJob } from "@/lib/api/repos";
import { getProviders } from "@/lib/api/providers";
import { Button } from "@repowise-dev/ui/ui/button";
import {
  AddRepoWizard,
  type AddRepoWizardAdapter,
  type AddRepoWizardLabels,
} from "@repowise-dev/ui/onboarding/add-repo-wizard";
import { useTranslations } from "next-intl";

interface Props {
  /** Render as a sidebar button (icon + label) vs standalone button */
  variant?: "sidebar" | "default";
  /** Controlled open state — pass both to drive the dialog from an external trigger. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Hide the built-in trigger button (for externally-triggered use). */
  showTrigger?: boolean;
}

export function AddRepoDialog({
  variant = "default",
  open: controlledOpen,
  onOpenChange,
  showTrigger = true,
}: Props) {
  const { mutate } = useSWRConfig();
  const router = useRouter();
  const t = useTranslations("repos");
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = controlledOpen ?? uncontrolledOpen;
  const setOpen = onOpenChange ?? setUncontrolledOpen;

  const adapter: AddRepoWizardAdapter = useMemo(
    () => ({
      createRepo: async (input) => {
        const repo = await createRepo({
          name: input.name,
          local_path: input.local_path,
          url: input.url,
          default_branch: input.default_branch,
          settings: input.wiki_style ? { wiki_style: input.wiki_style } : undefined,
          // Register first; the wizard runs preflight (provider check + cost
          // estimate) before committing to generation spend.
          index: false,
        });
        await mutate("/api/repos");
        return { id: repo.id, name: repo.name };
      },
      preflight: (repoId) => preflightIndex(repoId),
      startIndex: (repoId) => startIndexJob(repoId),
      getProviderStatus: async () => {
        const res = await getProviders();
        if (res.active.provider) return res.active;
        // No model: ask which agent CLIs are signed in (a short process per
        // CLI), so the wizard can offer one for the docs.
        const detected = await getProviders(undefined, { detect: true }).catch(() => null);
        const signedIn = (detected?.providers ?? [])
          .filter((p) => p.detected === "signed_in")
          .map((p) => p.name);
        return { ...res.active, signedIn };
      },
      settingsHref: "/settings/models",
      onDone: (repoId, jobId) => {
        toast.success(
          jobId ? t("addDialog.toastStarted") : t("addDialog.toastAdded"),
        );
        router.push(`/repos/${repoId}/overview`);
        router.refresh();
      },
    }),
    [mutate, router, t],
  );
  const labels: AddRepoWizardLabels = {
    title: t("addDialog.title"),
    lede: t("addDialog.lede"),
    name: t("addDialog.name"),
    localPath: t("addDialog.localPath"),
    localPathHint: t("addDialog.localPathHint"),
    remoteUrl: t("addDialog.remoteUrl"),
    optional: t("addDialog.optional"),
    branch: t("addDialog.branch"),
    docStyle: t("addDialog.docStyle"),
    cancel: t("addDialog.cancel"),
    submit: t("addDialog.submit"),
    submitting: t("addDialog.submitting"),
  };

  return (
    <>
      {!showTrigger ? null : variant === "sidebar" ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-secondary)] transition-colors"
        >
          <Plus className="h-3.5 w-3.5 shrink-0" />
          <span>{t("addDialog.trigger")}</span>
        </button>
      ) : (
        <Button variant="default" size="sm" onClick={() => setOpen(true)}>
          <Plus className="h-4 w-4 mr-1" />
          {t("addDialog.trigger")}
        </Button>
      )}

      <AddRepoWizard adapter={adapter} open={open} onOpenChange={setOpen} labels={labels} />
    </>
  );
}
