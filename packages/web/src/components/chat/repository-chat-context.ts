import type {
  ChatContext,
  ChatContextKind,
  ChatContextTargetKind,
} from "@repowise-dev/ui/chat";
import { getRepoBreadcrumbSegmentLabel } from "@/components/layout/repo-breadcrumb-label";

interface SearchParamsReader {
  get(name: string): string | null;
  getAll?(name: string): string[];
}

const CONTEXT_QUERY_KEYS = [
  "page", "commit", "file", "node", "view", "package", "focus", "module", "tab", "lens",
] as const;

/** Keep workspace-only query state (conversation/artifact/compare) out of chat context identity. */
export function getRepositoryChatContextQuery(searchParams: SearchParamsReader): string {
  const relevant = new URLSearchParams();
  for (const key of CONTEXT_QUERY_KEYS) {
    const values = searchParams.getAll?.(key) ?? [searchParams.get(key)].filter((value): value is string => value !== null);
    for (const value of values) relevant.append(key, value);
  }
  return relevant.toString();
}

interface RouteDefinition {
  kind: ChatContextKind;
  targetKind?: ChatContextTargetKind;
}

const ROUTES: Readonly<Record<string, RouteDefinition>> = {
  overview: { kind: "overview" },
  docs: { kind: "documentation", targetKind: "documentation" },
  wiki: { kind: "documentation", targetKind: "documentation" },
  architecture: { kind: "architecture" },
  c4: { kind: "architecture" },
  graph: { kind: "graph" },
  "knowledge-graph": { kind: "graph" },
  zoom: { kind: "graph" },
  "code-health": { kind: "health" },
  health: { kind: "health" },
  coverage: { kind: "health" },
  refactoring: { kind: "refactoring" },
  production: { kind: "health" },
  "refactoring-targets": { kind: "refactoring" },
  files: { kind: "file", targetKind: "path" },
  symbols: { kind: "symbol", targetKind: "symbol" },
  modules: { kind: "module", targetKind: "module" },
  commits: { kind: "commit", targetKind: "commit" },
  owners: { kind: "contributor", targetKind: "person" },
  ownership: { kind: "contributor", targetKind: "person" },
  decisions: { kind: "decision", targetKind: "decision" },
  hotspots: { kind: "risk" },
  "dead-code": { kind: "dead-code" },
  "blast-radius": { kind: "blast-radius" },
  risk: { kind: "risk" },
  security: { kind: "security" },
  costs: { kind: "usage" },
  settings: { kind: "settings" },
  stats: { kind: "settings" },
  chat: { kind: "chat" },
};

/** Page kinds whose route reads its selected files from `?file=`. */
const RISK_FILE_TARGET_KINDS = new Set<ChatContextKind>([
  "risk",
  "dead-code",
  "blast-radius",
]);

function decodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

const ARCHITECTURE_VIEW_LABELS: Readonly<Record<string, string>> = {
  communities: "Map",
  files: "Files",
  tree: "Tree",
  coupling: "Coupling",
  packages: "Third-party",
  symbols: "Symbols",
};

const HEALTH_TAB_LABELS: Readonly<Record<string, string>> = {
  triage: "Overview",
  performance: "Performance",
  findings: "Findings",
  coverage: "Tests",
  "dead-code": "Dead Code",
  security: "Security",
  impact: "Blast Radius",
};

const HEALTH_LENS_LABELS: Readonly<Record<string, string>> = {
  health: "Health",
  maintainability: "Maintainability",
  performance: "Performance",
  churn: "Churn",
};

function queryTargets(searchParams: SearchParamsReader | undefined, key: string): string[] {
  const raw = searchParams?.getAll?.(key) ?? [searchParams?.get(key) ?? ""];
  return [...new Set(raw.map((value) => value.trim()).filter(Boolean))];
}

function joinedTargets(searchParams: SearchParamsReader | undefined, key: string): string {
  return queryTargets(searchParams, key).slice(0, 8).join(", ").slice(0, 1800);
}

function resolveEarlyRoute(route: string, subRoute?: string): ChatContext | null {
  if (route === "docs" && subRoute === "coverage") {
    return { kind: "health", label: "Tests" };
  }
  // A view of the docs, not a page called "drift".
  if (route === "docs" && subRoute === "drift") {
    return { kind: "documentation", label: "Doc drift" };
  }
  if (
    (route === "code-health" || route === "health") &&
    subRoute === "refactoring-targets"
  ) {
    return { kind: "refactoring", label: "Refactoring Targets" };
  }
  return null;
}

function resolveArchitectureTarget(
  definition: RouteDefinition,
  searchParams?: SearchParamsReader,
): { target: string; targetKind?: ChatContextTargetKind } {
  const isArchitecture =
    definition.kind === "architecture" || definition.kind === "graph";
  if (!isArchitecture) {
    return { target: "", targetKind: undefined };
  }
  const architectureNode = joinedTargets(searchParams, "node");
  const architectureView = searchParams?.get("view") ?? "";
  const architecturePackage =
    architectureView === "packages" ? joinedTargets(searchParams, "package") : "";
  const architectureFocus =
    definition.kind === "graph" || architectureView === "coupling"
      ? joinedTargets(searchParams, "focus")
      : "";
  const architectureModule = joinedTargets(searchParams, "module");
  const target =
    architecturePackage || architectureNode || architectureFocus || architectureModule;
  const targetKind: ChatContextTargetKind | undefined = architecturePackage
    ? "dependency"
    : architectureModule && !architectureNode && !architectureFocus
      ? "module"
      : target
        ? "path"
        : undefined;
  return { target, targetKind };
}

function routeLabel(
  definition: RouteDefinition,
  route: string,
  target: string,
  searchParams?: SearchParamsReader,
): string {
  let label = getRepoBreadcrumbSegmentLabel(route);
  if (!target && definition.kind === "architecture") {
    const view = searchParams?.get("view") ?? "";
    const viewLabel = ARCHITECTURE_VIEW_LABELS[view];
    if (viewLabel) label = `${label} · ${viewLabel}`;
  }
  if (!target && definition.kind === "health") {
    const tab = searchParams?.get("tab") ?? "";
    const lens = searchParams?.get("lens") ?? "";
    const detailLabel = HEALTH_TAB_LABELS[tab] ?? HEALTH_LENS_LABELS[lens];
    if (detailLabel) label = `${label} · ${detailLabel}`;
  }
  return label;
}

/** Convert the OSS repository router into the portable shared chat contract. */
export function getRepositoryChatContext(
  pathname: string,
  searchParams?: SearchParamsReader,
): ChatContext {
  const match = pathname.match(/^\/repos\/[^/]+(?:\/(.*))?\/?$/);
  const segments = (match?.[1] ?? "")
    .split("/")
    .filter(Boolean)
    .map(decodeSegment);
  const route = segments[0];

  if (!route) return { kind: "repository", label: "Repository" };

  const early = resolveEarlyRoute(route, segments[1]);
  if (early) return early;

  const definition = ROUTES[route] ?? { kind: "repository" as const };
  const routeTarget = segments.slice(1).join("/");
  const docsTarget = route === "docs" ? joinedTargets(searchParams, "page") : "";
  const commitTarget = route === "commits" ? joinedTargets(searchParams, "commit") : "";
  const selectedFiles =
    route === "code-health" ||
    route === "health" ||
    route === "production" ||
    RISK_FILE_TARGET_KINDS.has(definition.kind)
      ? joinedTargets(searchParams, "file")
      : "";
  const arch = resolveArchitectureTarget(definition, searchParams);
  const target =
    docsTarget || commitTarget || selectedFiles || arch.target || routeTarget;
  const targetKind: ChatContextTargetKind | undefined =
    docsTarget
      ? "documentation"
      : commitTarget
        ? "commit"
        : selectedFiles
          ? "path"
          : arch.targetKind ?? (target ? definition.targetKind : undefined);

  const label = routeLabel(definition, route, target, searchParams);

  return {
    kind: definition.kind,
    label,
    ...(target ? { target } : {}),
    ...(targetKind ? { targetKind } : {}),
  };
}
