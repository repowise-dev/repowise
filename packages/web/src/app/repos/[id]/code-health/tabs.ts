/**
 * Code Health's tab list, and where its retired tabs went. The one source the
 * page, its legacy redirect, and the route-link guard all read.
 *
 * Three tabs: the Map (once "triage"), Findings and Dead code. Tests,
 * Security and Production (once the Performance tab) became pages of their
 * own, Doc drift a Docs view, and blast radius the Commits page's "Review a
 * change" view.
 */

import { Bug, LayoutDashboard, Scissors, type LucideIcon } from "lucide-react";
import { reviewHref } from "@/lib/changes";

export const CODE_HEALTH_TABS = ["map", "findings", "dead-code"] as const;
export type CodeHealthTabId = (typeof CODE_HEALTH_TABS)[number];

/** The tab with no `?tab=`. */
export const DEFAULT_TAB: CodeHealthTabId = "map";

/**
 * Label key under `views.codeHealth` and the tab's mark. The icons are
 * identity, not status: monochrome and inheriting the tab's color.
 */
export const TAB_DEFS: Record<CodeHealthTabId, { labelKey: string; icon: LucideIcon }> = {
  map: { labelKey: "tabs.map", icon: LayoutDashboard },
  findings: { labelKey: "tabs.findings", icon: Bug },
  "dead-code": { labelKey: "tabs.deadCode", icon: Scissors },
};

/**
 * Retired ids that still open a tab here. `triage` is the Map's old name;
 * `heatmap` and `hotspots` were churn tabs the Map's churn lens replaced;
 * `modules` folded into its hub layer and `trend` into the section under it.
 */
export const TAB_ALIASES: Record<string, CodeHealthTabId> = {
  triage: "map",
  heatmap: "map",
  hotspots: "map",
  modules: "map",
  trend: "map",
};

/** Tabs that left Code Health, by the id their old links carry. */
export const MOVED_TABS = ["coverage", "security", "doc-drift", "impact", "performance"] as const;

/** The tab a `?tab=` value opens. */
export function resolveCodeHealthTab(rawTab: string | null): CodeHealthTabId {
  if (rawTab) {
    const aliased = TAB_ALIASES[rawTab];
    if (aliased) return aliased;
    if ((CODE_HEALTH_TABS as readonly string[]).includes(rawTab)) return rawTab as CodeHealthTabId;
  }
  return DEFAULT_TAB;
}

/**
 * The Production page with every parameter the old tab link carried, minus
 * the two that only chose the tab. Its filters, open cause and drawers read
 * the same names there.
 */
function productionHref(base: string, params: URLSearchParams): string {
  const rest = new URLSearchParams(params);
  rest.delete("tab");
  rest.delete("pillar");
  const qs = rest.toString();
  return qs ? `${base}/production?${qs}` : `${base}/production`;
}

/**
 * Where a link to a tab that moved out should land now, carrying the
 * parameters its new home reads; null when the tab is still here.
 */
export function movedTabHref(repoId: string, params: URLSearchParams): string | null {
  const base = `/repos/${repoId}`;
  // `?pillar=performance` predates the tab; it still means Production unless
  // the link also names a tab that is still here.
  const tab = params.get("tab") || (params.get("pillar") === "performance" ? "performance" : null);
  switch (tab) {
    case "coverage":
      return `${base}/tests`;
    case "security":
      return `${base}/security`;
    case "doc-drift": {
      const document = params.get("document");
      return document
        ? `${base}/docs/drift?document=${encodeURIComponent(document)}`
        : `${base}/docs/drift`;
    }
    case "impact":
      return reviewHref(repoId, { file: params.getAll("file") });
    case "performance":
      return productionHref(base, params);
    default:
      return null;
  }
}
