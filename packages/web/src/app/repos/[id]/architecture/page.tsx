"use client";

/**
 * Architecture — `/repos/[id]/architecture`.
 *
 * Tabs are DATASETS, not zoom levels:
 *   - Map       — the dependency graph, at community or file scope, or as the
 *                 outline (`?view=tree`)
 *   - Coupling  — files that tend to change together
 *   - Packages  — the declared third-party dependency registry
 *   - Symbols   — the searchable symbol index
 *
 * How zoomed out the graph is — communities vs files — is a different axis and
 * has exactly one control, `GraphScopeSwitcher`, in the section header beside
 * the graph. That control carries the tree scope too, since it is a third way
 * of presenting the same file graph rather than a dataset of its own. It used
 * to be steered from here *and* from a pill cluster floating on the canvas,
 * which put "Communities" on screen twice and left "Explore" as a tab meaning
 * "the graph, but not communities".
 *
 * The tab named "Packages" was "Dependencies", which collided with the graph
 * itself: the Map tab *is* the dependency graph, so a sibling tab called
 * Dependencies read as the same thing at a different zoom. It lists declared
 * third-party packages, so it says that.
 *
 * ## URL state
 *
 * One param per axis, no two params saying the same thing:
 *   - `?view=`   communities | files | tree | coupling | packages | symbols
 *   - `?signal=` dead | hot — which overlay is lit on the graph
 *   - `?module=` a path prefix the file scope is filtered to
 *   - `?community=` the community the file scope is drilled into. One axis with
 *     `?module=`: both narrow the file graph, so at most one is ever set.
 *   - `?show=` which non-production files the community views count
 *     (`tests,examples,docs`); absent means production only. `external` in
 *     the same list draws third-party modules in the Files view.
 *
 * `view=tree` is the third reading of the file graph, under the Map tab with
 * the other two: the same payload as an outline. It is a scope rather than a
 * tab for the reason above — tabs are datasets and this is the file dataset
 * again — and it is steered from the same `GraphScopeSwitcher` the canvas uses,
 * which both views render.
 *
 * `?view=` and `?viewMode=` used to encode the same axis twice — `view=explore`
 * and `viewMode=full` both meant "the file graph", and they could disagree.
 * Scope now lives in `?view=` and nothing else carries it. Old links keep
 * working: the legacy spellings are aliased below, and a legacy `?viewMode=` is
 * translated into `?view=`/`?signal=` on first read.
 *
 * The curated layered view ("Knowledge Graph") is a separate top-level route
 * (`/knowledge-graph`); the legacy `?view=layers` alias redirects there.
 */

import { use, useCallback, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useQueryState, useQueryStates, parseAsStringLiteral } from "nuqs";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { ViewTabs } from "@repowise-dev/ui/shared/view-tabs";
import { ErrorBoundary } from "@repowise-dev/ui/shared";
import { GraphView } from "@/components/architecture/graph-view";
import { CodeGraphTreeView } from "@/components/architecture/code-graph-tree-view";
import { DependenciesView } from "@/components/architecture/dependencies-view";
import { SymbolTableWrapper as SymbolTable } from "@/components/symbols/symbol-table-wrapper";
import { SymbolIndexHeader } from "@repowise-dev/ui/symbols";
import { COUPLING_DISCLAIMER } from "@repowise-dev/ui/coupling";
import { CouplingTab } from "@/components/coupling/coupling-tab";
import { couplingUrlParsers } from "@/components/coupling/coupling-url";

// The curated layered view now lives under the dedicated Knowledge Graph route.
const KNOWLEDGE_GRAPH_VIEWS = new Set(["layers"]);

/** Canonical `?view=` values. The first three are all the Map tab. */
const CANONICAL = ["communities", "files", "tree", "coupling", "packages", "symbols"] as const;
type CanonicalView = (typeof CANONICAL)[number];

/** Everything `?view=` accepts, canonical values plus legacy spellings. */
const VIEWS = [...CANONICAL, "map", "explore", "deps", "graph", "layers"] as const;
type ArchView = (typeof VIEWS)[number];

/** Legacy `?view=` spellings → canonical. `graph` predates the tab split and
 *  `explore` was the file-graph half of the old Map/Explore pair. */
const VIEW_ALIASES: Record<string, CanonicalView> = {
  map: "communities",
  graph: "communities",
  explore: "files",
  deps: "packages",
};

/** Legacy `?viewMode=` values → the `?view=` + `?signal=` they now mean. */
const LEGACY_VIEW_MODES: Record<string, { view: CanonicalView; signal?: "dead" | "hot" }> = {
  architecture: { view: "communities" },
  // The modules scope is gone; its nearest honest destination is the file
  // graph, where "modules" is now a filter rather than a separate canvas.
  module: { view: "files" },
  full: { view: "files" },
  dead: { view: "files", signal: "dead" },
  hotfiles: { view: "files", signal: "hot" },
  // "unified" lit dead AND hot at once; the node filter is exclusive now, so
  // it resolves to the one the old toolbar rendered as active.
  unified: { view: "files", signal: "dead" },
};

// Which tab a canonical view renders under. All three graph scopes are the Map tab.
const TAB_FOR_VIEW: Record<CanonicalView, string> = {
  communities: "map",
  files: "map",
  tree: "map",
  coupling: "coupling",
  packages: "packages",
  symbols: "symbols",
};

const TAB_PANEL_ID = "architecture-tab-panel";

/** Landing view when a tab is clicked, and for the page with no `?view=`.
 *
 * Map opens on Files. It used to open on Communities, because Files was 1,500
 * circles with nothing to read them by. Files now draws each community as a
 * named cluster with its bands and ranked file names, and a hover shows one
 * file's real edges, so it answers "what is this repo made of" and "what does
 * this file touch" on first paint. `?view=communities` still lands there.
 */
const DEFAULT_VIEW: CanonicalView = "files";
const DEFAULT_VIEW_FOR_TAB: Record<string, CanonicalView> = {
  map: DEFAULT_VIEW,
  coupling: "coupling",
  packages: "packages",
  symbols: "symbols",
};

export default function ArchitecturePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id: repoId } = use(params);
  const router = useRouter();
  const t = useTranslations("views.architecture");
  const tCoupling = useTranslations("coupling");
  const [rawView, setView] = useQueryState(
    "view",
    parseAsStringLiteral(VIEWS).withDefault(DEFAULT_VIEW),
  );
  const [viewModeParam, setViewModeParam] = useQueryState("viewMode");
  const [, setSignal] = useQueryState("signal");
  const [, setModule] = useQueryState("module");
  const [, setCommunity] = useQueryState("community");
  const [, setShow] = useQueryState("show");
  const [, setFocus] = useQueryState("focus");
  const [, setNode] = useQueryState("node");
  const [, setCouplingUrl] = useQueryStates(couplingUrlParsers);

  // The curated layers view now lives at /knowledge-graph. `?view=layers`
  // redirects there so shared links keep working.
  const redirectsToKnowledgeGraph = KNOWLEDGE_GRAPH_VIEWS.has(rawView);
  useEffect(() => {
    if (redirectsToKnowledgeGraph) {
      router.replace(`/repos/${repoId}/knowledge-graph?view=code`);
    }
  }, [redirectsToKnowledgeGraph, repoId, router]);

  // Translate a legacy `?viewMode=` once, then drop it. Doing this as an effect
  // (rather than reading it every render) means the URL converges on the new
  // shape instead of carrying both spellings forever.
  const legacy = viewModeParam ? LEGACY_VIEW_MODES[viewModeParam] : undefined;
  useEffect(() => {
    if (!legacy) return;
    void setView(legacy.view);
    void setSignal(legacy.signal ?? null);
    void setViewModeParam(null);
  }, [legacy, setView, setSignal, setViewModeParam]);

  const view: CanonicalView =
    legacy?.view ?? VIEW_ALIASES[rawView] ?? (rawView as CanonicalView);
  const activeTab = TAB_FOR_VIEW[view] ?? "map";
  const tabs: { id: string; label: string }[] = [
    { id: "map", label: t("tabs.map") },
    { id: "coupling", label: t("tabs.coupling") },
    { id: "packages", label: t("tabs.packages") },
    { id: "symbols", label: t("tabs.symbols") },
  ];

  // Leaving a tab drops the params that only meant something inside it, so the
  // URL never carries a `signal=hot` into the Packages table where nothing
  // reads it and nothing shows it.
  const handleTabChange = useCallback(
    (id: string) => {
      void setView(DEFAULT_VIEW_FOR_TAB[id] ?? DEFAULT_VIEW);
      // `?focus=` means a file path in Coupling and the literal "relationships"
      // in Third-party, so carrying it across pins one tab's value in the
      // other's vocabulary. Cleared on every change, not just when leaving.
      void setFocus(null);
      if (id !== "map") {
        void setSignal(null);
        void setModule(null);
        void setCommunity(null);
        void setShow(null);
        void setNode(null);
      }
      if (id !== "coupling") void setCouplingUrl(null);
    },
    [setView, setFocus, setSignal, setModule, setCommunity, setShow, setNode, setCouplingUrl],
  );

  const handleScopeChange = useCallback(
    (next: "communities" | "files" | "tree") => {
      void setView(next);
    },
    [setView],
  );

  if (redirectsToKnowledgeGraph) {
    return null;
  }

  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 px-[var(--page-pad)] pt-3">
        <ViewTabs
          tabs={tabs}
          value={activeTab}
          onValueChange={handleTabChange}
          panelId={TAB_PANEL_ID}
        />
      </div>

      {/* The panel is a flex sibling, not a ViewTabs child: the Map is a
          full-height canvas that sizes itself from this box. */}
      <div
        id={TAB_PANEL_ID}
        role="tabpanel"
        aria-labelledby={`${TAB_PANEL_ID}-tab-${activeTab}`}
        tabIndex={0}
        className="min-h-0 flex-1 overflow-auto"
      >
        {activeTab === "map" && view === "tree" && (
          <CodeGraphTreeView
            repoId={repoId}
            scope="tree"
            onScopeChange={handleScopeChange}
          />
        )}
        {activeTab === "map" && view !== "tree" && (
          <GraphView
            repoId={repoId}
            scope={view === "files" ? "files" : "communities"}
            onScopeChange={handleScopeChange}
          />
        )}
        {activeTab === "packages" && <DependenciesView repoId={repoId} />}
        {activeTab === "symbols" && (
          <PageFrame maxWidth="wide">
            <SymbolIndexHeader />
            <SymbolTable repoId={repoId} />
          </PageFrame>
        )}
        {activeTab === "coupling" && (
          <PageFrame maxWidth="wide">
            {/* The tab is already named Coupling, so the page carries the
                disclaimer alone rather than a second page title. */}
            <p className="max-w-[68ch] text-sm text-[var(--color-text-secondary)]">
              {COUPLING_DISCLAIMER}
            </p>
            {/* Contain a render throw to the tab instead of letting it reach
                the route boundary and blank the page. */}
            <ErrorBoundary title={tCoupling("loadFailed")}>
              <CouplingTab repoId={repoId} />
            </ErrorBoundary>
          </PageFrame>
        )}
      </div>
    </div>
  );
}
