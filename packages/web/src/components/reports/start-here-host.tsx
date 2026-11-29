"use client";

/** Overview's "Start here" and ownership posture: the living report, loaded after the page. */

import Link from "next/link";
import { useCallback } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import { useTranslations } from "next-intl";
import type { AgentPromptFlavor } from "@repowise-dev/types/agent-prompts";
import { OwnershipPosture } from "@repowise-dev/ui/overview";
import { StartHereBlock, ownershipPosture } from "@repowise-dev/ui/report/first-look";
import { writeClipboard } from "@repowise-dev/ui/health/ai-prompt-button";
import { getFirstLook, getFirstLookPrompt } from "@/lib/api/reports";
import { useFirstLookCopy } from "./first-look-copy";
import { firstLookKey } from "./first-look-view";

/** The report, from the cache entry the report page shares: opening it after Overview costs nothing. */
function useReport(repoId: string) {
  return useSWR(firstLookKey(repoId), () => getFirstLook(repoId, { flavor: "generic" })).data;
}

export function StartHereHost({ repoId }: { repoId: string }) {
  const copy = useFirstLookCopy();
  const t = useTranslations("views.firstLook.copy");
  const data = useReport(repoId);
  const href = `/repos/${repoId}/report`;
  const loadPrompt = useCallback(
    async (item: string, flavor: AgentPromptFlavor) =>
      (await getFirstLookPrompt(repoId, { item }, flavor)).text,
    [repoId],
  );
  const share = useCallback(() => {
    void writeClipboard(new URL(href, window.location.origin).href).then((ok) =>
      ok ? toast.success(t("linkCopied")) : toast.error(t("copyFailed")),
    );
  }, [href, t]);
  if (!data) return null;
  return (
    <StartHereBlock
      report={data.report}
      href={href}
      loadPrompt={loadPrompt}
      onShare={share}
      copy={copy}
      LinkComponent={Link}
    />
  );
}

/** "7 of 7 components rest on one person", beside the health figure. */
export function OwnershipPostureHost({ repoId }: { repoId: string }) {
  const t = useTranslations("overview.verdict");
  const data = useReport(repoId);
  const posture = ownershipPosture(data?.report.sections.find((s) => s.key === "ownership"));
  if (!posture) return null;
  return (
    <OwnershipPosture
      single={posture.single}
      components={posture.components}
      href={`/repos/${repoId}/owners`}
      LinkComponent={Link}
      copy={{
        ownershipLabel: t("ownershipLabel"),
        ownershipSentence: (single, components) => t("ownershipSentence", { single, components }),
        ownershipLink: t("ownershipLink"),
      }}
    />
  );
}
