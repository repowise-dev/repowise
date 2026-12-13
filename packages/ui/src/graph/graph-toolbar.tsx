"use client";

import {
  Route,
  Skull,
  Flame,
  Workflow,
  Search,
  X,
  ChevronDown,
} from "lucide-react";
import { memo, useState } from "react";
import { Popover, PopoverTrigger, PopoverContent } from "../ui/popover";
import { FIELD_CLASS } from "../ui/input";
import { cn } from "../lib/cn";

/**
 * No "risk" member. There was one, and it painted `pagerank * 3` through
 * green/amber/red thresholds of 0.3 and 0.7 (`sigma/use-sigma.ts`). PageRank is
 * a probability distribution summing to 1 across every node, so on any repo
 * above roughly ten files nothing can reach 0.233 — the highest value in this
 * codebase's own index is 0.036, which is 0.108 after the ×3. The lens was
 * green by construction, on every repo, always.
 *
 * It was also spending the green/amber/red band vocabulary that rule 2
 * reserves for real health readouts, on centrality — so a reader who learned
 * those colours from Code Health was being taught the opposite thing here.
 *
 * The product does have a real defect-risk score, but `graph_nodes` carries no
 * health column, so an honest lens needs the payload to gain one first. Until
 * then this ships two lenses that both encode something true.
 */
export type ColorMode = "language" | "community";
export type ViewMode = "full" | "architecture" | "dead" | "hotfiles" | "unified";
export type LayoutMode = "hierarchical" | "force" | "radial";
export type GraphTheme = "light" | "dark";

/**
 * Orthogonal model:
 *   Scope ("which subset of nodes do we render?")
 *     × Overlays ("which signals do we highlight on top?")
 *
 * The legacy ViewMode is preserved as the wire/state format so existing
 * callers and query-param routing keep working. The helpers below convert
 * freely in both directions.
 *
 * There is no "modules" scope. It drew one circle per top-level directory,
 * and on this repo `packages/` held 69% of the files — a list that skewed is a
 * bad canvas. It is now a module *filter* over the file graph (see
 * `use-module-filter`), which cost a scope, an endpoint, a breadcrumb trail,
 * drill-down state and expand-on-double-click, and gained a control that
 * partitions the repo instead of pretending to.
 */
export type Scope = "architecture" | "full";
export type Overlay = "dead" | "hot";

export function scopeOverlaysToViewMode(scope: Scope, overlays: ReadonlySet<Overlay>): ViewMode {
  const hasDead = overlays.has("dead");
  const hasHot = overlays.has("hot");
  if (hasDead && hasHot) return "unified";
  if (hasDead) return "dead";
  if (hasHot) return "hotfiles";
  return scope; // "architecture" | "full"
}

export function viewModeToScopeOverlays(view: ViewMode): { scope: Scope; overlays: Set<Overlay> } {
  switch (view) {
    case "architecture":
      return { scope: "architecture", overlays: new Set() };
    case "dead":
      return { scope: "full", overlays: new Set(["dead"]) };
    case "hotfiles":
      return { scope: "full", overlays: new Set(["hot"]) };
    case "unified":
      return { scope: "full", overlays: new Set(["dead", "hot"]) };
    case "full":
    default:
      return { scope: "full", overlays: new Set() };
  }
}

interface GraphToolbarProps {
  viewMode: ViewMode;
  /**
   * @deprecated The All/Hot/Dead filter moved to {@link GraphNodeFilter}, which
   * renders beside the node count it changes. Accepted and ignored here so an
   * out-of-tree host compiles while it ports.
   */
  onViewChange?: ((mode: ViewMode) => void) | undefined;
  /**
   * @deprecated The colour-by control is gone from the header. Community is
   * the reading both scopes are drawn in (clusters, bands and the key all
   * speak it), and a Language toggle in the Files row repainted the nodes
   * while the bands and cluster names stayed in community hues. The mode
   * itself still works (`?colorMode=language`, keys 1/2); accepted and
   * ignored here so an out-of-tree host compiles while it ports.
   */
  colorMode?: ColorMode | undefined;
  /** @deprecated See {@link GraphToolbarProps.colorMode}. */
  onColorModeChange?: ((mode: ColorMode) => void) | undefined;
  /**
   * @deprecated Removed. The control was titled "Hide test files" and filtered
   * *search results* only — `activeSignals` never reached the renderer, so
   * every test file stayed drawn. Accepted and ignored rather than shipping a
   * button that does not do what it says.
   */
  hideTests?: boolean | undefined;
  /** @deprecated See {@link GraphToolbarProps.hideTests}. */
  onHideTestsChange?: ((v: boolean) => void) | undefined;
  /** @deprecated Fit lives with the zoom controls on the canvas
   *  (`SigmaControls`); a second copy in the header was one of the header
   *  row's seven controls. Accepted and ignored. */
  onFitView?: (() => void) | undefined;
  showPathFinder: boolean;
  onTogglePathFinder: () => void;
  /** Hosts without a path-finder implementation hide the toggle entirely. */
  pathFinderAvailable?: boolean;
  /** Shown but inert while the graph loads: a trace panel needs the graph,
   *  and one opened early would land beside it and squeeze the map. */
  traceDisabled?: boolean | undefined;
  showFlows: boolean;
  onToggleFlows: () => void;
  searchQuery: string;
  onSearchChange: (q: string) => void;
  searchMatchCount?: number;
  searchTotalCount?: number;
  onSearchKeyDown?: (e: React.KeyboardEvent<HTMLInputElement>) => void;
  /**
   * @deprecated The layout toggle is gone. Its only alternative to the seed
   * was ELK, capped at 500 nodes, below the loader's 1,500-node floor: on any
   * repo big enough to want it, it could never run. Accepted and ignored.
   */
  layoutMode?: LayoutMode | undefined;
  /** @deprecated See {@link GraphToolbarProps.layoutMode}. */
  onLayoutModeChange?: ((mode: LayoutMode) => void) | undefined;
  /** @deprecated The shortcuts button moved to the key row under the canvas
   *  (`GraphLegend`'s `trailing`); `?` still opens it. Accepted and ignored. */
  onToggleHelp?: (() => void) | undefined;
  /** @deprecated See {@link GraphToolbarProps.layoutMode}. */
  hierarchicalDisabledReason?: string | undefined;
  copy?: Partial<GraphToolbarCopy> | undefined;
}

export interface GraphToolbarCopy {
  trace: string;
  traceTitle: string;
  /** Title when the host has no path finder. */
  traceTitleFlowsOnly: string;
  traceAriaPathOpen: string;
  traceAriaFlowsOpen: string;
  findPath: string;
  executionFlows: string;
  searchPlaceholder: string;
  searchLabel: string;
  clearSearch: string;
}

export const GRAPH_TOOLBAR_COPY: GraphToolbarCopy = {
  trace: "Trace",
  traceTitle: "Trace a dependency path or an execution flow",
  traceTitleFlowsOnly: "Trace an execution flow",
  traceAriaPathOpen: "Trace: dependency path open",
  traceAriaFlowsOpen: "Trace: execution flows open",
  findPath: "Find dependency path",
  executionFlows: "Execution flows",
  searchPlaceholder: "Search nodes…",
  searchLabel: "Search graph nodes",
  clearSearch: "Clear search",
};

// No scope cluster here. Scope is one axis and it now has one control, in the
// section header (`GraphScopeSwitcher`), following the Code Health precedent —
// floating it over the diagram while the page tabs steered the same axis is
// what made "Communities" appear twice on one screen.

// Node filter = exclusive All / Hot / Dead segmented control. Hot and dead
// files are near-disjoint sets, so the old pair of independent toggles read
// as an AND filter and mostly produced an empty view when both were lit; a
// single exclusive control matches how the affordance is read.
const NODE_FILTERS: { id: Overlay | "all"; icon?: typeof Skull }[] = [
  { id: "all" },
  { id: "hot", icon: Flame },
  { id: "dead", icon: Skull },
];

export interface GraphNodeFilterCopy {
  label: string;
  filters: Record<Overlay | "all", { label: string; hint: string }>;
}

export const GRAPH_NODE_FILTER_COPY: GraphNodeFilterCopy = {
  label: "Node filter",
  filters: {
    all: { label: "All", hint: "Show every node" },
    hot: { label: "Hot", hint: "High-churn files" },
    dead: { label: "Dead", hint: "Dead-code files" },
  },
};

// Trace sits beside the scope switcher and reads as its peer: the same 12px
// type and hairline border. It was a 10px tertiary glyph-and-word, which is
// the size and tone the contrast audit fails.
const itemActiveClass =
  "border-[var(--color-selection-border)] bg-[var(--color-selection-wash)] text-[var(--color-text-primary)]";
const itemIdleClass =
  "border-[var(--color-border-default)] text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-wash-hover)] hover:text-[var(--color-text-primary)]";
const itemClass =
  "flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** Segmented control, matching `coupling-explorer`'s: counts live inside the
 *  segments rather than in a caption beside them. */
const segmentGroupClass =
  "inline-flex overflow-hidden rounded-md border border-[var(--color-border-default)]";
const segmentClass =
  "shrink-0 whitespace-nowrap border-r border-[var(--color-border-default)] px-2 py-1.5 text-[10px] font-medium transition-colors last:border-r-0 sm:py-1";

/**
 * Exclusive All / Hot / Dead node filter, rendered beside the node count it
 * changes rather than in the header.
 *
 * A control whose entire effect is "how many nodes are drawn" belongs next to
 * the figure reporting that number — DESIGN_LANGUAGE.md's rule that a control
 * must change the same dataset its caption counts.
 *
 * No totals inside the segments. They would be repo-wide, sitting a few pixels
 * from a node count that is view-scoped, with nothing saying the two figures
 * count different sets. `OverlayCountChip` already reconciles them as
 * "380 of 412" in the canvas status row, where there is room to say so.
 */
export function GraphNodeFilter({
  viewMode,
  onViewChange,
  className,
  copy,
}: {
  viewMode: ViewMode;
  onViewChange: (mode: ViewMode) => void;
  className?: string | undefined;
  copy?: Partial<GraphNodeFilterCopy> | undefined;
}) {
  const c = { ...GRAPH_NODE_FILTER_COPY, ...copy };
  const { scope, overlays } = viewModeToScopeOverlays(viewMode);
  const active: Overlay | "all" = overlays.has("dead")
    ? "dead"
    : overlays.has("hot")
      ? "hot"
      : "all";

  return (
    <div
      role="radiogroup"
      aria-label={c.label}
      className={`${segmentGroupClass} ${className ?? ""}`}
    >
      {NODE_FILTERS.map((f) => {
        const Icon = f.icon;
        const isActive = active === f.id;
        return (
          <button
            key={f.id}
            type="button"
            role="radio"
            aria-checked={isActive}
            title={c.filters[f.id].hint}
            onClick={() =>
              onViewChange(
                scopeOverlaysToViewMode(
                  scope,
                  new Set<Overlay>(f.id === "all" ? [] : [f.id]),
                ),
              )
            }
            className={`${segmentClass} ${
              isActive
                ? "bg-[var(--color-selection-wash)] text-[var(--color-text-primary)]"
                : "text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-wash-hover)] hover:text-[var(--color-text-primary)]"
            }`}
          >
            <span className="inline-flex items-center gap-1">
              {Icon && <Icon className="h-3 w-3" />}
              {c.filters[f.id].label}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * The header row's canvas controls: Trace (path finder, execution flows) and
 * Search. The host puts the narrowing control and the scope switcher beside
 * it, so the Files row reads Showing / Communities|Files / Trace / Search,
 * with room for Export. It carried seven more (two layout glyphs, two colour
 * glyphs, fit, help and a mobile disclosure for all of them); each is gone or
 * moved, and the deprecated props say where.
 */
export const GraphToolbar = memo(function GraphToolbar({
  viewMode,
  showPathFinder,
  onTogglePathFinder,
  pathFinderAvailable = true,
  traceDisabled,
  showFlows,
  onToggleFlows,
  searchQuery,
  onSearchChange,
  searchMatchCount,
  searchTotalCount,
  onSearchKeyDown,
  copy,
}: GraphToolbarProps) {
  const c = { ...GRAPH_TOOLBAR_COPY, ...copy };
  const [traceOpen, setTraceOpen] = useState(false);
  // Derive scope from the legacy ViewMode so this component remains the single
  // source of truth — callers can continue to round-trip the wire-format
  // `viewMode` value through query params without translation.
  const { scope: activeScope } = viewModeToScopeOverlays(viewMode);

  // The constellation has no file nodes to trace between, so Trace is hidden
  // there rather than shown in a half-working state.
  const isConstellation = activeScope === "architecture";

  const traceActive = showPathFinder || showFlows;

  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      {/* Path finding and execution flows are two uncommon actions that were
          two unlabelled glyphs. DESIGN_LANGUAGE.md: do not abbreviate an
          uncommon action to make it fit. One named control, opened on demand,
          carries both with their words. */}
      {!isConstellation && (
        <Popover open={traceOpen} onOpenChange={setTraceOpen}>
          <PopoverTrigger asChild>
            <button
              type="button"
              disabled={traceDisabled}
              className={`${itemClass} ${traceActive ? itemActiveClass : itemIdleClass} disabled:pointer-events-none disabled:opacity-50`}
              title={pathFinderAvailable ? c.traceTitle : c.traceTitleFlowsOnly}
              // Not colour alone. The two buttons this replaced each carried
              // their own `aria-pressed`; without this a reader who cannot see
              // the accent has to open the menu to learn a trace panel is
              // already open.
              aria-label={
                showPathFinder
                  ? c.traceAriaPathOpen
                  : showFlows
                    ? c.traceAriaFlowsOpen
                    : c.trace
              }
            >
              <Route className="w-3 h-3" />
              <span>{c.trace}</span>
              <ChevronDown className="w-3 h-3" />
            </button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-56 p-1">
            {pathFinderAvailable && (
              <button
                type="button"
                onClick={() => {
                  setTraceOpen(false);
                  onTogglePathFinder();
                }}
                aria-pressed={showPathFinder}
                className={`flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-xs transition-colors hover:bg-[var(--color-bg-wash-hover)] ${
                  showPathFinder
                    ? "bg-[var(--color-selection-wash)] font-medium text-[var(--color-text-primary)]"
                    : "text-[var(--color-text-primary)]"
                }`}
              >
                <Route className="h-3.5 w-3.5 shrink-0" />
                {c.findPath}
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setTraceOpen(false);
                onToggleFlows();
              }}
              aria-pressed={showFlows}
              className={`flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-xs transition-colors hover:bg-[var(--color-bg-wash-hover)] ${
                showFlows
                  ? "bg-[var(--color-selection-wash)] font-medium text-[var(--color-text-primary)]"
                  : "text-[var(--color-text-primary)]"
              }`}
            >
              <Workflow className="h-3.5 w-3.5 shrink-0" />
              {c.executionFlows}
            </button>
          </PopoverContent>
        </Popover>
      )}

      {/* A bordered field of its own width, so it stops stretching to whatever
          the widest neighbour needs. */}
      <div className="relative">
        <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-[var(--color-text-tertiary)]" />
        <input
          type="text"
          value={searchQuery}
          onChange={(e) => onSearchChange(e.target.value)}
          onKeyDown={onSearchKeyDown}
          placeholder={c.searchPlaceholder}
          aria-label={c.searchLabel}
          className={cn(FIELD_CLASS, "w-40 py-1.5 pl-7 pr-14 text-xs sm:w-36 lg:w-48")}
        />
        <span className="absolute right-2 top-1/2 flex -translate-y-1/2 items-center gap-1">
          {searchQuery && searchMatchCount != null && searchTotalCount != null && (
            <span className="whitespace-nowrap font-mono text-[10px] tabular-nums text-[var(--color-text-tertiary)]">
              {searchMatchCount}/{searchTotalCount}
            </span>
          )}
          {searchQuery && (
            <button
              onClick={() => onSearchChange("")}
              aria-label={c.clearSearch}
              className="text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </span>
      </div>
    </div>
  );
});
