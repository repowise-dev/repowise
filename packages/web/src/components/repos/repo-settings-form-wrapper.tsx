"use client";

import { useRef, useState } from "react";
import { toast } from "sonner";
import { GeneralForm } from "@repowise-dev/ui/settings/general-form";
import type { GeneralFormLabels } from "@repowise-dev/ui/settings/general-form";
import { ConfirmDialog } from "@repowise-dev/ui/ui/confirm-dialog";
import { fullResyncRepo, updateRepo } from "@/lib/api/repos";
import type { RepoResponse } from "@/lib/api/types";
import { DEFAULT_WIKI_STYLE } from "@repowise-dev/types";
import type { RepoSettingsValue, WikiStyle } from "@repowise-dev/types/settings";
import { toFriendlyMessage } from "@repowise-dev/ui/lib/errors";
import { useTranslations } from "next-intl";

interface Props {
  repo: RepoResponse;
}

export function RepoSettingsFormWrapper({ repo }: Props) {
  const t = useTranslations("repos");
  const currentStyle =
    (repo.settings?.wiki_style as WikiStyle | undefined) ?? DEFAULT_WIKI_STYLE;

  const value: RepoSettingsValue = {
    name: repo.name,
    default_branch: repo.default_branch,
    exclude_patterns:
      (repo.settings?.exclude_patterns as string[] | undefined) ?? [],
    wiki_style: currentStyle,
  };

  // When the style changes on save, offer to regenerate the wiki in the new
  // voice (the persisted style only takes effect on the next generation).
  // Fields autosave one at a time, so compare with the last saved style, not
  // the one the page loaded with.
  const savedStyle = useRef<WikiStyle>(currentStyle);
  const [regenOpen, setRegenOpen] = useState(false);
  const [pendingStyle, setPendingStyle] = useState<WikiStyle | null>(null);
  const [regenLoading, setRegenLoading] = useState(false);

  async function handleSubmit(next: RepoSettingsValue) {
    const nextStyle = next.wiki_style ?? DEFAULT_WIKI_STYLE;
    try {
      await updateRepo(repo.id, {
        name: next.name,
        default_branch: next.default_branch,
        settings: {
          ...repo.settings,
          exclude_patterns: next.exclude_patterns,
          wiki_style: nextStyle,
        },
      });
      if (nextStyle !== savedStyle.current) {
        savedStyle.current = nextStyle;
        setPendingStyle(nextStyle);
        setRegenOpen(true);
      }
    } catch (err) {
      toast.error(toFriendlyMessage(err, t("settings.saveFailed")));
      throw err;
    }
  }

  async function handleRegenerate() {
    setRegenLoading(true);
    try {
      await fullResyncRepo(repo.id);
      toast.info(t("settings.regenQueued"));
      setRegenOpen(false);
    } catch (err) {
      toast.error(
        toFriendlyMessage(err, t("settings.regenFailed")),
      );
    } finally {
      setRegenLoading(false);
    }
  }

  return (
    <>
      <GeneralForm
        value={value}
        onSubmit={handleSubmit}
        autosave
        localPath={repo.local_path}
        remoteUrl={repo.url ?? undefined}
        labels={t.raw("generalForm") as GeneralFormLabels}
      />
      <ConfirmDialog
        open={regenOpen}
        onOpenChange={setRegenOpen}
        title={t("settings.regenTitle")}
        description={t("settings.regenDescription", {
          style: pendingStyle ?? "",
        })}
        confirmLabel={t("settings.regenConfirm")}
        cancelLabel={t("settings.regenCancel")}
        loading={regenLoading}
        onConfirm={() => void handleRegenerate()}
      />
    </>
  );
}
