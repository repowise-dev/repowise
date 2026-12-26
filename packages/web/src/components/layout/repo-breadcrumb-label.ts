const SEGMENT_LABELS: Record<string, string> = {
  overview: "Overview",
  docs: "Docs",
  chat: "Chat",
  architecture: "Architecture",
  "code-health": "Code Health",
  coverage: "Tests",
  tests: "Tests",
  drift: "Doc drift",
  refactoring: "Refactoring",
  "refactoring-targets": "Refactoring Targets",
  report: "Report",
  stats: "Stats",
  trend: "Trend",
  search: "Search",
  graph: "Graph",
  symbols: "Symbols",
  ownership: "Ownership",
  hotspots: "Hotspots",
  "dead-code": "Dead Code",
  "blast-radius": "Blast Radius",
  decisions: "Decisions",
  commits: "Commits",
  changes: "Changes",
  owners: "Ownership",
  modules: "Modules",
  wiki: "Wiki",
  health: "Code Health",
  costs: "Usage & Savings",
  risk: "Risk",
  production: "Production",
  security: "Security",
  settings: "Settings",
  setup: "Setup",
  "knowledge-graph": "Knowledge Graph",
  zoom: "Zoom Map",
  files: "Files",
};

/**
 * Message keys under the `breadcrumb` namespace for the configured segments.
 *
 * Kept beside the English labels so the two cannot drift: every key here has
 * a matching entry in `messages/en.json` under `breadcrumb`, and a segment
 * with no key (a dynamic id, an unknown route) falls back to the decoded
 * segment itself.
 */
export const SEGMENT_MESSAGE_KEYS: Record<string, string> = {
  review: "review",
  overview: "overview",
  docs: "docs",
  chat: "chat",
  architecture: "architecture",
  "code-health": "codeHealth",
  coverage: "coverage",
  tests: "tests",
  drift: "docDrift",
  refactoring: "refactoring",
  "refactoring-targets": "refactoringTargets",
  report: "report",
  stats: "stats",
  trend: "trend",
  search: "search",
  graph: "graph",
  symbols: "symbols",
  ownership: "ownership",
  hotspots: "hotspots",
  "dead-code": "deadCode",
  "blast-radius": "blastRadius",
  decisions: "decisions",
  commits: "commits",
  changes: "changes",
  owners: "owners",
  modules: "modules",
  wiki: "wiki",
  health: "health",
  costs: "costs",
  risk: "risk",
  production: "production",
  security: "security",
  settings: "settings",
  setup: "setup",
  "knowledge-graph": "knowledgeGraph",
  zoom: "zoom",
  files: "files",
};

export function getRepoBreadcrumbSegmentMessageKey(
  segments: readonly string[],
  index: number,
): string | undefined {
  if (index === 1 && segments[0] === "decisions") return "decision";
  if (index === 1 && segments[0] === "docs" && segments[1] === "coverage") return "docFreshness";
  return SEGMENT_MESSAGE_KEYS[segments[index]];
}

/** Whether a step above the page on screen is a page itself. A folder of a file and the modules index are not. */
export function isRepoBreadcrumbPage(segments: readonly string[], index: number): boolean {
  if (segments[0] === "files") return index === 0;
  return !(segments[0] === "modules" && index === 0);
}

export function getRepoBreadcrumbSegmentLabel(segment: string): string {
  if (SEGMENT_LABELS[segment]) return SEGMENT_LABELS[segment];

  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}
