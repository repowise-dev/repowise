import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";

/** A translator for the `overview.ask` keys. */
export type AskTranslator = (key: string, values?: Record<string, string>) => string;

/** A suggested question: a short label to show, and the full question it sends. */
export interface AskSuggestion {
  label: string;
  /** Names the full path or the whole decision title, so the answer is not about a clipped one. */
  prompt: string;
}

const MAX_SUGGESTIONS = 4;
const MIN_SUGGESTIONS = 3;

/** A path's last segment: the label names the file, the question carries its whole path. */
function fileName(path: string): string {
  return path.split("/").filter(Boolean).at(-1) ?? path;
}

/**
 * The openers any indexed repo can answer, named for `repo`: its tour, its
 * riskiest files and its unused code, the fallbacks of the first prompts the
 * CLI and MCP hand an agent (`FIRST_PROMPTS` tour, risky, unused).
 */
const REPO_OPENERS = ["tour", "risky", "unused"] as const;

/**
 * Questions for the ask box built from this repo's own summary: its busiest
 * hotspot, its lowest-scoring file, its newest decision and its health trend.
 * Topped up with openers about `repoName` itself when the index has too
 * little to ask about, so no question names code the repo does not have.
 */
export function overviewAskSuggestions(
  summary: OverviewSummaryResponse,
  t: AskTranslator,
  repoName: string,
): AskSuggestion[] {
  const out: AskSuggestion[] = [];
  const hotspot = summary.top_hotspots[0]?.file_path;
  if (hotspot) {
    out.push({ label: t("ask.hotspotOwnersLabel", { name: fileName(hotspot) }), prompt: t("ask.hotspotOwners", { path: hotspot }) });
  }
  const worst = summary.health.worst_performer_path;
  if (worst && worst !== hotspot) {
    out.push({ label: t("ask.worstFileLabel", { name: fileName(worst) }), prompt: t("ask.worstFile", { path: worst }) });
  }
  const decision = summary.recent_decisions[0]?.title;
  if (decision) out.push({ label: t("ask.decisionLabel"), prompt: t("ask.decision", { title: decision }) });
  if (summary.health.history.length >= 2) out.push({ label: t("ask.trendLabel"), prompt: t("ask.trend") });
  for (const key of REPO_OPENERS) {
    if (out.length >= MIN_SUGGESTIONS) break;
    out.push({ label: t(`ask.${key}Label`), prompt: t(`ask.${key}`, { repo: repoName }) });
  }
  return out.slice(0, MAX_SUGGESTIONS);
}
