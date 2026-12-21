"use client";

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import type { NextAction, WorkspaceActionsResponse } from "@repowise-dev/types/actions";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import { actionHref, type NextActionsCopy } from "@repowise-dev/ui/overview";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import {
  WorkspaceNextActions,
  type WorkspaceNextActionsCopy,
} from "@repowise-dev/ui/workspace/workspace-next-actions";
import { getActionPrompt } from "@/lib/api/actions";
import { doNextHref } from "./do-next-href";

async function loadPrompt(repoId: string, action: NextAction, flavor: AgentPromptFlavor) {
  return (await getActionPrompt(repoId, action.id, { flavor })).text;
}

/** The list's own words in the active locale. The actions' text is the server's. */
function useCopy(): WorkspaceNextActionsCopy {
  const t = useTranslations("views.workspace.next");
  return useMemo(
    () => ({
      title: t("title"),
      timeFrame: t("timeFrame"),
      week: t("week"),
      weekHint: t("weekHint"),
      quarter: t("quarter"),
      quarterHint: t("quarterHint"),
      statusWork: (total, repos, horizon) => t("statusWork", { total, repos, horizon }),
      statusClear: (checked, horizon) => t("statusClear", { checked, horizon }),
      statusPartial: (checked, notChecked, horizon) =>
        t("statusPartial", { checked, notChecked, horizon }),
      statusNoneChecked: t("statusNoneChecked"),
      acrossRepositories: t("acrossRepositories"),
      previewCaption: t("previewCaption"),
      previewCaptionCross: t("previewCaptionCross"),
      showAll: t("showAll"),
      hideAll: t("hideAll"),
      openRow: (title) => t("openRow", { title }),
      allIn: (count, alias) => t("allIn", { count, alias }),
      openIn: (alias) => t("openIn", { alias }),
      clearNote: t("clearNote"),
      notIncluded: (list) => t("notIncluded", { list }),
    }),
    [t],
  );
}

/** The full list's row words, from the repository Overview's own catalog. */
function useRowCopy(): Partial<NextActionsCopy> {
  const t = useTranslations("overview.next");
  const tSeverity = useTranslations("overview.attention.severity");
  return useMemo(
    () => ({
      openDetails: t("openDetails"),
      effort: (effort) => t(`effort.${effort}`),
      worthCheck: t("worthCheck"),
      openRow: (title) => t("openRow", { title }),
      moreFor: (title) => t("moreFor", { title }),
      severity: (severity) => tSeverity(severity),
    }),
    [t, tSeverity],
  );
}

/** The local app's routes for the workspace "Do next"; the list is shared. */
export function WorkspaceNextActionsPanel({ data }: { data: WorkspaceActionsResponse }) {
  const copy = useCopy();
  const rowCopy = useRowCopy();
  return (
    <WorkspaceNextActions
      data={data}
      copy={copy}
      rowCopy={rowCopy}
      LinkComponent={Link}
      hrefFor={(repoId, action) =>
        actionHref(action, `/repos/${repoId}`, { performancePath: "production" })
      }
      repoHref={doNextHref}
      fileHref={(repoId, path) => fileEntityPath(`/repos/${repoId}`, path)}
      contractsHref="/workspace/contracts"
      loadPrompt={loadPrompt}
    />
  );
}
