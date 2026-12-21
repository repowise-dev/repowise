import type { RepoRowsCopy } from "@repowise-dev/ui/overview";

/** The minimal translator shape this needs; next-intl's `t` fits. */
type Translator = (key: string, values?: Record<string, string | number>) => string;

/**
 * `RepoRows`' words in the active locale, from the `repoRows` catalog, for
 * every page that lists repositories (the dashboard and the workspace
 * overview), so the two lists read the same in every language.
 */
export function repoRowsCopy(t: Translator): RepoRowsCopy {
  return {
    health: t("health"),
    noHealth: t("noHealth"),
    files: (count) => t("files", { count }),
    docsFresh: (pct, pages) => t("docsFresh", { pct, pages }),
    hotspots: (count) => t("hotspots", { count }),
    unusedExports: (count) => t("unusedExports", { count }),
    synced: (time) => t("synced", { time }),
    colRepository: t("colRepository"),
    colHotspots: t("colHotspots"),
    colDocs: t("colDocs"),
    colUnused: t("colUnused"),
    colIndexed: t("colIndexed"),
    markMissing: t("markMissing"),
    markNeedsIndex: t("markNeedsIndex"),
    markIndexing: t("markIndexing"),
    markFailed: t("markFailed"),
    markBehind: t("markBehind"),
    lineNeedsIndex: t("lineNeedsIndex"),
    lineMissing: t("lineMissing"),
    lineIndexing: t("lineIndexing"),
    lineFailed: (reason) => (reason ? t("lineFailedReason", { reason }) : t("lineFailed")),
  };
}
