import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";

/** A translator for the `overview.ask` keys. */
export type AskTranslator = (key: string, values?: Record<string, string>) => string;

const MAX_SUGGESTIONS = 4;
const MIN_SUGGESTIONS = 3;
const TITLE_CHARS = 60;

function clip(text: string): string {
  return text.length > TITLE_CHARS ? `${text.slice(0, TITLE_CHARS - 1).trimEnd()}…` : text;
}

/**
 * The openers any indexed repo can answer, named for `repo`: its tour, its
 * riskiest files and its unused code, the fallbacks of the first prompts the
 * CLI and MCP hand an agent (`FIRST_PROMPTS` tour, risky, unused).
 */
const REPO_OPENERS = ["ask.tour", "ask.risky", "ask.unused"] as const;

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
): string[] {
  const out: string[] = [];
  const hotspot = summary.top_hotspots[0]?.file_path;
  if (hotspot) out.push(t("ask.hotspotOwners", { path: hotspot }));
  const worst = summary.health.worst_performer_path;
  if (worst && worst !== hotspot) out.push(t("ask.worstFile", { path: worst }));
  const decision = summary.recent_decisions[0]?.title;
  if (decision) out.push(t("ask.decision", { title: clip(decision) }));
  if (summary.health.history.length >= 2) out.push(t("ask.trend"));
  for (const key of REPO_OPENERS) {
    if (out.length >= MIN_SUGGESTIONS) break;
    out.push(t(key, { repo: repoName }));
  }
  return out.slice(0, MAX_SUGGESTIONS);
}
