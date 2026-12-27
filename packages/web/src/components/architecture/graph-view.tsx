"use client";

import { useCallback, useMemo, useState } from "react";
import useSWR from "swr";
import { useQueryState } from "nuqs";
import { useSearchParams } from "next/navigation";
import { GraphFlow } from "@/components/graph/graph-flow";
import { GraphDocPanel } from "@/components/graph/graph-doc-panel";
import { GraphTruncationBanner, truncationFigures } from "@repowise-dev/ui/graph/graph-truncation-banner";
import {
  GraphScopeSwitcher,
  GraphNarrowingSelect,
  type GraphScope,
} from "@repowise-dev/ui/graph/graph-scope-controls";
import type { ModuleGroup } from "@repowise-dev/ui/graph/use-module-filter";
import { getGraph } from "@/lib/api/graph";
import { useCommunities } from "@/lib/hooks/use-graph";
import type { GraphExportResponse } from "@/lib/api/types";
import { PRODUCTION_ONLY, type GraphPopulation } from "@repowise-dev/types/graph";
import { useTranslations } from "next-intl";
import { useGraphMapCopy } from "@/components/graph/use-graph-map-copy";

type ViewMode = "full" | "architecture" | "dead" | "hotfiles" | "unified";
type ColorMode = "language" | "community";

// `?colorMode=risk` links predate the removal of that lens; an unlisted value
// falls through to the "community" default rather than erroring.
const VALID_COLOR_MODES = new Set<ColorMode>(["language", "community"]);

/** `?show=tests,docs` ↔ the population flags. Absent or empty = production only.
 *  `external` rides in the same list: it is the same question ("which files
 *  that are not this repo's own code are drawn"), asked of the Files view. */
const POPULATION_KEYS = ["tests", "examples", "docs"] as const;
function parseShow(raw: string | null): GraphPopulation & { external: boolean } {
  const on = new Set((raw ?? "").split(",").map((s) => s.trim()));
  return {
    tests: on.has("tests"),
    examples: on.has("examples"),
    docs: on.has("docs"),
    external: on.has("external"),
  };
}
function serializeShow(p: GraphPopulation, external: boolean): string | null {
  const on: string[] = POPULATION_KEYS.filter((k) => p[k]);
  if (external) on.push("external");
  return on.length ? on.join(",") : null;
}

/** Signal → the canvas's internal ViewMode. */
function toViewMode(signal: string | null): ViewMode {
  if (signal === "dead") return "dead";
  if (signal === "hot") return "hotfiles";
  return "full";
}

export function GraphView({
  repoId,
  onScopeChange,
}: {
  repoId: string;
  /** The page owns `?view=`, so a scope the canvas does not draw (the tree)
   *  is handed straight up rather than swallowed here. */
  onScopeChange: (scope: GraphScope) => void;
}) {
  const t = useTranslations("architecture");
  const mapCopy = useGraphMapCopy();
  const searchParams = useSearchParams();
  const initialNode = searchParams.get("node");

  const colorModeParam = searchParams.get("colorMode");
  const initialColorMode = VALID_COLOR_MODES.has((colorModeParam ?? "") as ColorMode)
    ? (colorModeParam as ColorMode)
    : undefined;

  const [, setSelectedNode] = useQueryState("node");
  const [, setColorModeParam] = useQueryState("colorMode");
  const [signal, setSignal] = useQueryState("signal");
  const [activeModule, setActiveModule] = useQueryState("module");
  // The drill-down, as URL state, so "inside this community" is a link you can
  // share and restore. Written with nuqs' default `history: "replace"`, like
  // every other param on this page, so Back leaves the page rather than
  // stepping out of the community — the breadcrumb and Escape are the way up.
  const [communityParam, setCommunityParam] = useQueryState("community");
  const [showParam, setShowParam] = useQueryState("show");
  const show = useMemo(() => parseShow(showParam), [showParam]);
  const population = useMemo<GraphPopulation>(
    () =>
      showParam
        ? { tests: show.tests, examples: show.examples, docs: show.docs }
        : PRODUCTION_ONLY,
    [showParam, show],
  );
  const handlePopulationChange = useCallback(
    (next: GraphPopulation) => {
      void setShowParam(serializeShow(next, show.external));
    },
    [setShowParam, show.external],
  );
  const handleShowExternalChange = useCallback(
    (next: boolean) => {
      void setShowParam(serializeShow(population, next));
    },
    [setShowParam, population],
  );
  const [docNodeId, setDocNodeId] = useState<string | null>(null);
  const [graphLimit, setGraphLimit] = useState<number | undefined>(undefined);
  const [moduleGroups, setModuleGroups] = useState<ModuleGroup[]>([]);

  const viewMode = toViewMode(signal);

  // A non-numeric or absent `?community=` is simply "not drilled in", the same
  // as a bad `?colorMode=`: an old link degrades, it does not error.
  // Matched rather than coerced: `Number("")` and `Number(" ")` are both 0, so
  // a bare `?community=` would resolve to community zero, which is a real one.
  const activeCommunity =
    communityParam !== null && /^\d+$/.test(communityParam)
      ? Number(communityParam)
      : null;

  // The whole-repo file graph is not population-filtered, so its labels and
  // narrowing list are not either.
  const { communities } = useCommunities(
    repoId,
    activeCommunity !== null ? population : undefined,
  );

  // Only the unfiltered graph renders the capped `/api/graph` payload.
  // Each of the dead/hot signals has its own endpoint —
  // so neither the fetch nor the truncation banner belongs to them. The banner
  // used to show under the signals too, announcing "1,500 of 3,194 files" over
  // a canvas drawing 734 nodes that came from somewhere else entirely. An
  // entered community brings its own payload for the same reason.
  const usesFullGraph = !signal && activeCommunity === null;

  const { data: graphData } = useSWR<GraphExportResponse>(
    usesFullGraph ? `graph:${repoId}:${graphLimit ?? "default"}` : null,
    () => getGraph(repoId, graphLimit),
    { revalidateOnFocus: false, revalidateOnReconnect: false },
  );

  // Click a file node → open doc panel
  const handleNodeClick = useCallback(
    (nodeId: string, nodeType: string) => {
      if (nodeType !== "moduleGroup") {
        setDocNodeId((prev) => (prev === nodeId ? null : nodeId));
        void setSelectedNode(nodeId);
      }
    },
    [setSelectedNode],
  );

  // Double click or context menu "View Docs"
  const handleNodeViewDocs = useCallback(
    (nodeId: string) => {
      setDocNodeId((prev) => (prev === nodeId ? null : nodeId));
      void setSelectedNode(nodeId);
    },
    [setSelectedNode],
  );

  // The rail holds one panel, and the doc panel outranks the inspector, so a
  // doc left open would mask every later selection. Drop it once the selection
  // moves elsewhere.
  const handleSelectedNodeChange = useCallback((nodeId: string | null) => {
    setDocNodeId((prev) => (prev !== null && prev !== nodeId ? null : prev));
  }, []);

  // Opening a community also replaces the doc panel.
  const handleCommunityPanelOpen = useCallback(() => {
    setDocNodeId(null);
  }, []);

  // The canvas still owns the dead/hot node filter, and reports it as a
  // ViewMode. Scope changes never arrive this way any more — the switcher in
  // the header drives those — so this only has to keep `?signal=` honest.
  const handleViewModeChange = useCallback(
    (mode: ViewMode) => {
      void setSignal(mode === "dead" ? "dead" : mode === "hotfiles" ? "hot" : null);
    },
    [setSignal],
  );

  const handleColorModeChange = useCallback(
    (mode: ColorMode) => {
      void setColorModeParam(mode);
    },
    [setColorModeParam],
  );

  const handleScopeChange = useCallback(
    (next: GraphScope) => {
      // The tree is not narrowed by `?module=` or `?community=`, and a pin
      // left set would be there when the reader came back to the canvas.
      void setActiveModule(null);
      void setCommunityParam(null);
      // Asking for a scope is asking to stop looking at one pinned node.
      void setSelectedNode(null);
      onScopeChange(next);
    },
    [onScopeChange, setActiveModule, setCommunityParam, setSelectedNode],
  );

  // Entering or leaving a community, from the canvas (the panel, Escape, the
  // breadcrumb) or from the narrowing control. Leaving returns to all files.
  const handleActiveCommunityChange = useCallback(
    (next: number | null) => {
      void setCommunityParam(next === null ? null : String(next));
      // A `?node=` left over from opening a file's docs belongs to the graph
      // being left.
      void setSelectedNode(null);
      if (next !== null) {
        void setActiveModule(null);
        // A slice is its own payload and was never filtered to dead or hot
        // files, so a `?signal=` carried in would caption it with counts that
        // describe a graph nobody is looking at.
        void setSignal(null);
      }
    },
    [setCommunityParam, setActiveModule, setSelectedNode, setSignal],
  );

  const handleNarrowingChange = useCallback(
    ({ module, community }: { module: string | null; community: number | null }) => {
      // Community picks route through the same handler the canvas uses, so one
      // door does the reconciling (drop the `?node=` pin, drop `?signal=`)
      // however the reader asked.
      if (community !== null) {
        handleActiveCommunityChange(community);
        return;
      }
      void setCommunityParam(null);
      void setActiveModule(module);
    },
    [handleActiveCommunityChange, setCommunityParam, setActiveModule],
  );

  const headerControls = useMemo(
    () => (
      <div className="flex flex-wrap items-center gap-2">
        <GraphNarrowingSelect
          modules={moduleGroups}
          communities={communities}
          activeModule={activeModule}
          activeCommunity={activeCommunity}
          onChange={handleNarrowingChange}
          copy={mapCopy.narrowing}
        />
        <GraphScopeSwitcher
          scope="files"
          onScopeChange={handleScopeChange}
          copy={mapCopy.scope}
        />
      </div>
    ),
    [
      moduleGroups,
      communities,
      activeModule,
      activeCommunity,
      handleNarrowingChange,
      handleScopeChange,
      mapCopy,
    ],
  );

  return (
    <GraphFlow
      repoId={repoId}
      // No title. The tab above says "Map" and the scope switcher says how
      // it is drawn; the one line left is what to do with what you see.
      description={t("graph.filesDescription")}
      headerActions={headerControls}
      banner={
        // Only when the file scope actually got capped.
        usesFullGraph && graphData?.truncated && graphData.total_node_count != null ? (
          <GraphTruncationBanner
            {...truncationFigures(graphData)}
            limit={graphLimit ?? graphData.nodes.length}
            onLoadMore={(nextLimit) => setGraphLimit(nextLimit)}
            copy={mapCopy.truncation}
          />
        ) : undefined
      }
      rail={
        docNodeId ? (
          <GraphDocPanel
            repoId={repoId}
            nodeId={docNodeId}
            onClose={() => setDocNodeId(null)}
          />
        ) : undefined
      }
      // Scope is controlled: `?view=` is the single source of truth, so
      // back/forward and shared links restore it without a remount.
      viewMode={viewMode}
      activeModule={activeModule}
      activeCommunity={activeCommunity}
      onActiveCommunityChange={handleActiveCommunityChange}
      population={population}
      onPopulationChange={handlePopulationChange}
      showExternal={show.external}
      onShowExternalChange={handleShowExternalChange}
      // Same value the banner reports, so the caption and the canvas can
      // never disagree about how many files are drawn.
      graphLimit={graphLimit}
      onModuleGroupsChange={setModuleGroups}
      colorMode={initialColorMode ?? "community"}
      initialSelectedNode={initialNode}
      onNodeClick={handleNodeClick}
      onNodeViewDocs={handleNodeViewDocs}
      onCommunityPanelOpen={handleCommunityPanelOpen}
      onSelectedNodeChange={handleSelectedNodeChange}
      onViewModeChange={handleViewModeChange}
      onColorModeChange={handleColorModeChange}
    />
  );
}
