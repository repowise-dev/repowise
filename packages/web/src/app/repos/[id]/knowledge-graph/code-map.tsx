"use client";

/**
 * The code view of the Knowledge Graph.
 *
 * A continuous-zoom canvas of the system: start at the whole repo and zoom
 * *into* a card to reveal its layers, groups, folders and files, ranked by how
 * the system actually runs. The page wraps the shared `<ZoomCanvas>` with the
 * navigation chrome and keeps the focused node in the URL so a zoom state is
 * shareable.
 *
 * A full-bleed tool: one compact header row (title, where you are, search,
 * export) and the map takes every pixel of height below it. What sits on the
 * map is small, cornered and earns its place: the controls cluster bottom-left
 * (zoom, fit, up, the map key popover, the one-time gesture hint), the minimap
 * above it once you zoom in, and the detail sheet on the right edge while a
 * card is selected.
 *
 * The sheet overlays the canvas instead of taking a grid column: a column would
 * narrow the canvas, re-centre the camera on the new width and slide every card
 * under the pointer, so the next double-click hit a different card. The canvas
 * never resizes for chrome; it pans a selected card clear of the sheet only
 * when the card would sit underneath (`selectionInsetRight`).
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { parseAsString, useQueryState } from "nuqs";
import { useTranslations } from "next-intl";
import { PageFrame, PAGE_SHELL_TITLE } from "@repowise-dev/ui/shared/page-shell";
import { ZoomCanvas } from "@repowise-dev/ui/zoom";
import { indexRelationsByNode, summarizeRelations, testLayerIds } from "@repowise-dev/ui/zoom";
import type { ZoomCanvasHandle, ZoomMap, ZoomNode, ZoomRelation } from "@repowise-dev/ui/zoom";
import { useZoomMap } from "@/lib/hooks/use-graph";
import { ZoomBreadcrumb } from "@/components/zoom/zoom-breadcrumb";
import { ZoomSearch } from "@/components/zoom/zoom-search";
import { ZoomDetailPanel } from "@/components/zoom/zoom-detail-panel";
import { ZoomMapKey } from "@/components/zoom/zoom-map-key";
import { ZoomLinksLegend } from "@/components/zoom/zoom-links-legend";
import { ZoomHint } from "@/components/zoom/zoom-hint";
import { ZoomExportButton } from "@/components/zoom/zoom-export-button";
import { ZoomControls } from "@/components/zoom/zoom-controls";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";
import { ZOOM_FRAME, ZoomCanvasError, ZoomCanvasSkeleton } from "@/components/zoom/zoom-canvas-state";
import { useZoomCanvasLabels } from "@/components/zoom/use-zoom-canvas-labels";
import { ZOOM_SHEET_INSET_PX, ZoomSheet } from "@/components/zoom/zoom-sheet";
import { useZoomC4, ZoomC4Provider } from "@/components/zoom/zoom-detail-c4";
import {
  useGraphSince,
  ZoomSincePanel,
  ZoomSinceSections,
  ZoomSinceToggle,
} from "@/components/zoom/zoom-since";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

/** A stable identity, so an unselected render does not churn props. */
const EMPTY_RELATIONS: ZoomRelation[] = [];
/** How long the focus holds still before it is written to the URL. */
const FOCUS_URL_SETTLE_MS = 300;

/**
 * `write`, called only once the value has held still for `FOCUS_URL_SETTLE_MS`:
 * the URL follows the camera once it stops, since focus changes fire for every
 * node a fly passes through and each would be a history write.
 */
function useSettledWrite(write: (id: string | null) => unknown): (id: string | null) => void {
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  return useCallback(
    (id: string | null) => {
      clearTimeout(timer.current);
      timer.current = setTimeout(() => void write(id), FOCUS_URL_SETTLE_MS);
    },
    [write],
  );
}

/** Where the reader is on the map, and the ways to move: the canvas owns both, the URL keeps the focus. */
function useMapNavigation() {
  const canvasRef = useRef<ZoomCanvasHandle | null>(null);
  const [focusParam, setFocusParam] = useQueryState(
    "focus",
    parseAsString.withOptions({ history: "replace", shallow: true }),
  );
  const writeFocusParam = useSettledWrite(setFocusParam);
  const [chain, setChain] = useState<ZoomNode[]>([]);
  const [selected, setSelected] = useState<ZoomNode | null>(null);

  // Snapshot the initial URL focus once so later URL writes don't re-trigger a jump.
  const initialFocus = useRef(focusParam ?? undefined).current;

  const flyTo = useCallback((id: string) => {
    canvasRef.current?.flyTo(id);
  }, []);
  // Selection lives in the canvas; the page asks it to change and hears back
  // through `onSelect`, so the highlighted card and the sheet cannot disagree.
  const closeSheet = useCallback(() => {
    canvasRef.current?.select(null);
    canvasRef.current?.focus();
  }, []);
  const openCard = useCallback((id: string) => {
    // Select first: the sheet it opens is what the fly frames beside.
    canvasRef.current?.select(id);
    return canvasRef.current?.flyTo(id) ?? false;
  }, []);
  // The panel unmounts as the sheet opens; keyboard focus goes to the map.
  const pickFromPanel = useCallback(
    (id: string) => {
      openCard(id);
      canvasRef.current?.focus();
    },
    [openCard],
  );
  const onFocusChange = useCallback(
    (next: ZoomNode[]) => {
      setChain(next);
      const deepest = next[next.length - 1];
      // Root = no param.
      writeFocusParam(deepest && deepest.parent_id ? deepest.id : null);
    },
    [writeFocusParam],
  );
  return { canvasRef, initialFocus, chain, selected, setSelected, flyTo, closeSheet, openCard, pickFromPanel, onFocusChange };
}

type MapNavigation = ReturnType<typeof useMapNavigation>;
type SinceMode = ReturnType<typeof useGraphSince>;
type MapContainers = ReturnType<typeof useZoomC4>;

interface MapHeaderProps {
  repoId: string;
  /** Null until the map has loaded. */
  map: ZoomMap | null;
  loading: boolean;
  failed: boolean;
  nav: MapNavigation;
  sinceMode: SinceMode;
  showTestLinks: boolean;
  onShowTestLinks: (show: boolean) => void;
  switcher?: ReactNode;
}

/** One compact row: title, where you are, search, what is lit, export. */
function MapHeader({ repoId, map, loading, failed, nav, sinceMode, showTestLinks, onShowTestLinks, switcher }: MapHeaderProps) {
  const t = useTranslations("views.knowledgeGraph");
  // The toggle only means something when a test layer was set aside.
  const hasTestLayer = useMemo(() => (map ? testLayerIds(map).size > 0 : false), [map]);
  return (
    <header className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <h1 className={PAGE_SHELL_TITLE}>
        <span
          aria-hidden
          className="inline-flex shrink-0 text-[var(--color-text-tertiary)] [&_svg]:h-5 [&_svg]:w-5"
        >
          <VIEW_ICONS.knowledgeGraph />
        </span>
        {t("title")}
      </h1>
      {switcher}
      <div className="min-w-0 flex-1">
        <ZoomBreadcrumb chain={nav.chain} onCrumb={nav.flyTo} />
      </div>
      {/* Holds the search box's place while the map loads, so the header does not shift. */}
      {loading && <Skeleton aria-hidden className="h-[26px] w-60" />}
      {map && <ZoomSearch map={map} onPick={nav.openCard} />}
      {hasTestLayer && (
        <label className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
          <input
            type="checkbox"
            checked={showTestLinks}
            onChange={(event) => onShowTestLinks(event.target.checked)}
            className="h-4 w-4 rounded border-[var(--color-border-default)] accent-[var(--color-control-selected)]"
          />
          {t("showTestLinks")}
        </label>
      )}
      {map && <ZoomSinceToggle on={sinceMode.on} onChange={sinceMode.setOn} since={sinceMode.since} />}
      {/* The export has its own endpoint and does not need the zoom map, but
          a map that failed to load is the cheapest signal that this repo has
          nothing indexed to export either. */}
      <ZoomExportButton repoId={repoId} disabled={loading || failed} />
    </header>
  );
}

interface LoadedMapProps {
  repoId: string;
  map: ZoomMap;
  nav: MapNavigation;
  sinceMode: SinceMode;
  containers: MapContainers;
  container: string | null;
  showTestLinks: boolean;
}

/** The canvas and what sits on it: the controls, the map key and the sheet of the selected card. */
function LoadedMap({ repoId, map, nav, sinceMode, containers, container, showTestLinks }: LoadedMapProps) {
  const t = useTranslations("views.knowledgeGraph");
  const [relationVerbs, setRelationVerbs] = useState<ReadonlySet<string> | null>(null);
  // Indexed once per map rather than per selection: this repo ships 3,694
  // relations and both the sheet and the hover card read them.
  const relationsByNode = useMemo(() => indexRelationsByNode(map), [map]);
  // The verb vocabulary of *this* map, so the filter offers what is actually
  // drawable rather than the seven labels the backend can emit.
  const verbs = useMemo(() => summarizeRelations(map.relations ?? EMPTY_RELATIONS).verbs, [map]);
  const canvasLabels = useZoomCanvasLabels();
  const showStats = process.env.NODE_ENV === "development";
  const { chain, selected } = nav;
  const { since } = sinceMode;

  return (
    <div className={ZOOM_FRAME}>
      <ZoomCanvas
        ref={nav.canvasRef}
        data={map}
        initialFocusId={nav.initialFocus}
        onSelect={nav.setSelected}
        onFocusChange={nav.onFocusChange}
        showStats={showStats}
        relationVerbs={relationVerbs}
        highlightIds={sinceMode.highlightIds}
        showTestLinks={showTestLinks}
        relationsByNode={relationsByNode}
        selectionInsetRight={ZOOM_SHEET_INSET_PX}
        minimapClassName="bottom-14 left-3"
        labels={canvasLabels}
      />
      <ZoomControls canvas={nav.canvasRef} canGoUp={chain.length > 1}>
        <ZoomMapKey
          about={t("description")}
          verbs={verbs}
          totalFiles={map.total_files}
          unclaimedFiles={map.unclaimed_files ?? 0}
          selected={relationVerbs}
          onSelectedChange={setRelationVerbs}
          containers={containers.containers}
          container={container}
          onContainerChange={sinceMode.pickContainer}
          hasExternals={containers.hasExternals}
          linksLegend={
            <ZoomLinksLegend
              map={map}
              levelId={chain[chain.length - 1]?.id ?? map.root_id}
              relationVerbs={relationVerbs}
              showTestLinks={showTestLinks}
            />
          }
        />
        <ZoomHint />
      </ZoomControls>
      {sinceMode.on && !selected && <ZoomSincePanel since={since} onPick={nav.pickFromPanel} />}
      {selected && (
        <ZoomSheet onClose={nav.closeSheet}>
          <ZoomC4Provider value={containers.c4}>
            <ZoomDetailPanel
              node={selected}
              repoId={repoId}
              relations={relationsByNode.get(selected.id) ?? EMPTY_RELATIONS}
              relationVerbs={relationVerbs}
              onClose={nav.closeSheet}
              onZoom={nav.flyTo}
              extra={<ZoomSinceSections repoId={repoId} briefing={since.briefing} components={sinceMode.components} />}
            />
          </ZoomC4Provider>
        </ZoomSheet>
      )}
    </div>
  );
}

/** `switcher` sits beside the title when the repository has a services view too. */
export function CodeMap({ repoId, switcher }: { repoId: string; switcher?: ReactNode }) {
  const t = useTranslations("views.knowledgeGraph");
  const { zoomMap, error, isLoading, retry } = useZoomMap(repoId);
  const nav = useMapNavigation();
  const [container, setContainer] = useState<string | null>(null);
  const [showTestLinks, setShowTestLinks] = useState(false);
  const containers = useZoomC4(zoomMap, container);
  // "Since" mode: what changed lit on the map, every other card faint.
  const sinceMode = useGraphSince({
    repoId,
    zoomMap,
    selected: nav.selected,
    containerIds: containers.highlightIds,
    setContainer,
    open: nav.openCard,
  });
  const map = (!isLoading && zoomMap) || null;
  const shared = { repoId, nav, sinceMode, showTestLinks };

  return (
    <PageFrame maxWidth="wide" className="flex h-full min-h-0 flex-col gap-3 space-y-0">
      <MapHeader {...shared} map={map} loading={isLoading} failed={!!error} onShowTestLinks={setShowTestLinks} switcher={switcher} />
      {/* Said in full in the map key popover; kept here for screen readers,
          who meet the page before the canvas. */}
      <p className="sr-only">{t("description")}</p>

      {isLoading && <ZoomCanvasSkeleton />}
      {error && !isLoading && <ZoomCanvasError onRetry={() => void retry()} />}
      {map && <LoadedMap {...shared} map={map} containers={containers} container={container} />}
    </PageFrame>
  );
}
