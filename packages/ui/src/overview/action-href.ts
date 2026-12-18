import type { NextAction } from "@repowise-dev/types/actions";

import { attentionSourceHref } from "../dashboard/attention-href";
import { fileEntityPath } from "../shared/entity/routes";

export interface ActionHrefOptions {
  /**
   * Where performance evidence lives, relative to the prefix. Defaults to
   * Code Health's Performance tab; an app with a page of its own for it (the
   * local web app's `production`) names that page here.
   */
  performancePath?: string;
}

/**
 * Where an action's evidence lives, relative to the repo link prefix.
 *
 * A plain module, not beside the client component that renders the rows, so a
 * server page can call it too (see the note on `getDefaultHref`).
 */
export function actionHref(
  action: NextAction,
  prefix: string,
  options: ActionHrefOptions = {},
): string {
  const { path } = action.target;
  switch (action.surface) {
    case "file":
      return path ? fileEntityPath(prefix, path) : `${prefix}/code-health?tab=findings`;
    case "findings":
      return action.target.kind === "file" || action.target.kind === "symbol"
        ? fileEntityPath(prefix, path)
        : `${prefix}/code-health?tab=findings`;
    case "performance": {
      const page = `${prefix}/${options.performancePath ?? "code-health?tab=performance"}`;
      const opportunity = action.evidence_ids[0];
      if (!opportunity) return page;
      return `${page}${page.includes("?") ? "&" : "?"}opportunity=${encodeURIComponent(opportunity)}`;
    }
    case "coverage":
      return `${prefix}/code-health?tab=coverage`;
    case "commits":
      return `${prefix}/commits`;
    case "decisions":
      return action.target.kind === "decision" && path
        ? `${prefix}/decisions/${encodeURIComponent(path)}`
        : `${prefix}/decisions`;
    case "security":
      return attentionSourceHref("security", prefix);
    case "doc_drift":
      return attentionSourceHref("doc_drift", prefix);
    case "dead_code":
      return attentionSourceHref("dead_code", prefix);
    case "setup":
      // The Setup page (under the repo's settings) names each row by the
      // rule that raises it, and a plugin's row by its catalog id.
      return `${prefix}/settings/setup#${action.plugin ? `plugin-${action.plugin}` : action.rule}`;
    default:
      return prefix;
  }
}
