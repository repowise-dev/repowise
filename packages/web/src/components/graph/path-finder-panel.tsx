"use client";

import { useTranslations } from "next-intl";
import { PathFinderPanel as PathFinderPanelShell } from "@repowise-dev/ui/graph/path-finder-panel";
import { getGraphPath, searchNodes } from "@/lib/api/graph";

interface PathFinderPanelWrapperProps {
  repoId: string;
  onPathFound: (pathNodes: string[]) => void;
  onClear: () => void;
  onClose: () => void;
  initialFrom?: string;
  initialTo?: string;
}

export function PathFinderPanel({
  repoId,
  onPathFound,
  onClear,
  onClose,
  initialFrom = "",
  initialTo = "",
}: PathFinderPanelWrapperProps) {
  const t = useTranslations("architecture.pathFinder");
  return (
    <PathFinderPanelShell
      searchNodes={(query, limit) => searchNodes(repoId, query, limit)}
      findPath={(from, to) => getGraphPath(repoId, from, to)}
      onPathFound={onPathFound}
      onClear={onClear}
      onClose={onClose}
      initialFrom={initialFrom}
      initialTo={initialTo}
      copy={{
        title: t("title"),
        fromPlaceholder: t("fromPlaceholder"),
        toPlaceholder: t("toPlaceholder"),
        topHeading: t("topHeading"),
        submit: t("submit"),
        noPath: t("noPath"),
        hops: (count) => t("hops", { count }),
        clear: t("clear"),
        close: t("close"),
        nameMatch: t("nameMatch"),
        nameMatchHint: t("nameMatchHint"),
      }}
    />
  );
}
