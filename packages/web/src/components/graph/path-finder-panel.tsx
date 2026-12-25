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
      copy={{ nameMatch: t("nameMatch"), nameMatchHint: t("nameMatchHint") }}
    />
  );
}
