"use client";

import Link from "next/link";
import { useMemo } from "react";
import { useTranslations } from "next-intl";
import type { NextAction, WorkspaceActionsResponse } from "@repowise-dev/types/actions";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import { actionHref } from "@repowise-dev/ui/overview";
import {
  WorkspaceNextActions,
  type WorkspaceNextActionsCopy,
} from "@repowise-dev/ui/workspace/workspace-next-actions";
import { useNextActionsCopy } from "@/components/overview/next-actions-panel";
import { getActionPrompt } from "@/lib/api/actions";
import { doNextHref } from "./do-next-href";

async function loadPrompt(repoId: string, action: NextAction, flavor: AgentPromptFlavor) {
  return (await getActionPrompt(repoId, action.id, { flavor })).text;
}

/** The list's own words in the active locale. The actions' text is the server's. */
function useCopy(): WorkspaceNextActionsCopy {
  const t = useTranslations("views.workspace.next");
  const rows = useNextActionsCopy();
  return useMemo(
    () => ({
      title: t("title"),
      timeFrame: t("timeFrame"),
      week: t("week"),
      weekHint: t("weekHint"),
      quarter: t("quarter"),
      quarterHint: t("quarterHint"),
      fromQuarter: t("fromQuarter"),
      statusClear: (checked, horizon) => t("statusClear", { checked, horizon }),
      statusPartial: (checked, notChecked, horizon) =>
        t("statusPartial", { checked, notChecked, horizon }),
      statusNoneChecked: t("statusNoneChecked"),
      acrossRepositories: t("acrossRepositories"),
      showAll: t("showAll"),
      hideAll: t("hideAll"),
      allIn: (count, alias) => t("allIn", { count, alias }),
      openIn: (alias) => t("openIn", { alias }),
      moreRepos: (count) => t("moreRepos", { count }),
      clearNote: t("clearNote"),
      notIncluded: (list) => t("notIncluded", { list }),
      rows,
    }),
    [t, rows],
  );
}

/** The local app's routes for the workspace "Do next"; the list is shared. */
export function WorkspaceNextActionsPanel({ data }: { data: WorkspaceActionsResponse }) {
  const copy = useCopy();
  return (
    <WorkspaceNextActions
      data={data}
      copy={copy}
      LinkComponent={Link}
      hrefFor={(repoId, action) =>
        actionHref(action, `/repos/${repoId}`, { performancePath: "production" })
      }
      repoHref={doNextHref}
      contractsHref="/workspace/contracts"
      loadPrompt={loadPrompt}
    />
  );
}
