"use client";

import { useMemo, useRef, memo, type ReactNode } from "react";
import {
  X,
  FileText,
  Folder,
  ArrowDownToLine,
  ArrowUpFromLine,
} from "lucide-react";
import { SlashBreaks } from "../shared/file-path";
import { ACTION_LINK } from "../shared/link-styles";
import { Button } from "../ui/button";
import { ScrollArea } from "../ui/scroll-area";
import { languageColor } from "../lib/confidence";
import { formatNumber, topPercent } from "../lib/format";
import type { FileNodeData, ModuleNodeData } from "./elk-layout";
import type Graph from "graphology";
import type { SigmaNodeAttributes, SigmaEdgeAttributes } from "./sigma/types";
import { useGraphCommunityFamilies } from "./community-colors";

interface NeighborInfo {
  id: string;
  label: string;
  communityId: number;
  direction: "importer" | "import";
  /** Aggregated import count on the connecting edge (modules roll up many). */
  edgeCount: number;
}

export interface GraphInspectionPanelProps {
  nodeId: string;
  data: FileNodeData | ModuleNodeData;
  graph: Graph<SigmaNodeAttributes, SigmaEdgeAttributes> | null;
  allNodes: Map<string, FileNodeData>;
  communityLabel?: string | undefined;
  onClose: () => void;
  onNavigateToNode: (nodeId: string) => void;
  onViewDocs?: () => void;
  onViewSymbols?: (() => void) | undefined;
  /** Canonical file-page href — renders the primary "Open file page" action. */
  filePageHref?: string | undefined;
  /**
   * Where this file's evidence lives, so the graph stops being a cul-de-sac.
   * A dependency graph is exactly where "what breaks if I change this" gets
   * asked, and the answer is on other pages.
   *
   * All optional; an action is hidden when the host supplies no href. The two
   * that describe a *finding* are gated on the node carrying it as well
   * (`decisionsHref` on `hasDecision`, `deadCodeHref` on `isDead`) so they
   * cannot advertise a finding that is not there. `healthHref` and
   * `historyHref` are not gated: every file has a history tab and a health tab,
   * which state their own emptiness. One known near-miss: `hasDecision` counts
   * `proposed` decisions and the file page only renders its Decisions tab for
   * *governing* ones, so a proposed-only file lands on the page without it.
   */
  healthHref?: string | undefined;
  historyHref?: string | undefined;
  decisionsHref?: string | undefined;
  /** The dead-code findings list. Offered only for a node flagged dead. */
  deadCodeHref?: string | undefined;
  onFindPath?: (() => void) | undefined;
  onShowEgoGraph?: (() => void) | undefined;
  onExpandModule?: (() => void) | undefined;
  /** Whether the module is currently expanded (the action becomes Collapse). */
  isModuleExpanded?: boolean | undefined;
  egoDepth?: number | undefined;
  onEgoDepthChange?: ((depth: number) => void) | undefined;
  egoVisibleCount?: number | undefined;
}

function isModuleData(data: FileNodeData | ModuleNodeData): data is ModuleNodeData {
  return data.nodeType === "module";
}

function percentileOf(value: number, sorted: number[]): number {
  if (sorted.length === 0) return 0;
  let count = 0;
  for (const v of sorted) {
    if (v < value) count++;
    else break;
  }
  return Math.round((count / sorted.length) * 100);
}

export const GraphInspectionPanel = memo(function GraphInspectionPanel({
  nodeId,
  data,
  graph,
  allNodes,
  communityLabel,
  onClose,
  onNavigateToNode,
  onViewDocs,
  onViewSymbols,
  filePageHref,
  healthHref,
  historyHref,
  decisionsHref,
  deadCodeHref,
  onFindPath,
  onShowEgoGraph,
  onExpandModule,
  isModuleExpanded,
  egoDepth,
  onEgoDepthChange,
  egoVisibleCount,
}: GraphInspectionPanelProps) {
  const communityFamily = useGraphCommunityFamilies();
  const touchStartY = useRef<number | null>(null);
  const neighbors = useMemo(() => {
    if (!graph || !graph.hasNode(nodeId)) return [];
    const result: NeighborInfo[] = [];
    const seen = new Set<string>();
    graph.forEachOutEdge(nodeId, (_edge, attrs, _source, target) => {
      if (seen.has(target)) return;
      seen.add(target);
      const nd = allNodes.get(target);
      result.push({
        id: target,
        label: target.split("/").pop() ?? target,
        communityId: nd?.communityId ?? 0,
        direction: "import",
        edgeCount: attrs.edgeCount ?? 1,
      });
    });
    graph.forEachInEdge(nodeId, (_edge, attrs, source) => {
      if (seen.has(source)) return;
      seen.add(source);
      const nd = allNodes.get(source);
      result.push({
        id: source,
        label: source.split("/").pop() ?? source,
        communityId: nd?.communityId ?? 0,
        direction: "importer",
        edgeCount: attrs.edgeCount ?? 1,
      });
    });
    return result;
  }, [nodeId, graph, allNodes]);

  const { sortedPageranks, sortedBetweenness } = useMemo(() => {
    const prs: number[] = [];
    const bts: number[] = [];
    allNodes.forEach((nd) => {
      prs.push(nd.pagerank);
      bts.push(nd.betweenness);
    });
    prs.sort((a, b) => a - b);
    bts.sort((a, b) => a - b);
    return { sortedPageranks: prs, sortedBetweenness: bts };
  }, [allNodes]);

  const isMod = isModuleData(data);
  const inDegree = neighbors.filter((n) => n.direction === "importer").length;
  const outDegree = neighbors.filter((n) => n.direction === "import").length;
  const pagerankPct = !isMod ? percentileOf((data as FileNodeData).pagerank, sortedPageranks) : 0;
  const betweennessPct = !isMod ? percentileOf((data as FileNodeData).betweenness, sortedBetweenness) : 0;

  const headerIcon = isMod
    ? <Folder className="w-4 h-4 text-[var(--color-text-secondary)] mt-0.5 shrink-0" />
    : <FileText className="w-4 h-4 text-[var(--color-text-secondary)] mt-0.5 shrink-0" />;

  return (
    <div
      // Fills the shell's rail slot, which owns placement (sheet under lg,
      // grid column above). Keeps the swipe-to-dismiss gesture for the sheet.
      className="flex h-full min-h-0 flex-col"
      onTouchStart={(e) => {
        touchStartY.current = e.touches[0]?.clientY ?? null;
      }}
      onTouchEnd={(e) => {
        const start = touchStartY.current;
        touchStartY.current = null;
        // Matches the shell's rail breakpoint: above lg this is a grid column,
        // not a sheet, so there is nothing to swipe away.
        if (start == null || window.innerWidth >= 1024) return;
        const end = e.changedTouches[0]?.clientY ?? start;
        if (end - start > 80) onClose();
      }}
    >
      {/* Drag handle (mobile sheet only) */}
      <div className="flex justify-center py-1.5 lg:hidden" aria-hidden>
        <span className="h-1 w-9 rounded-full bg-[var(--color-border-default)]" />
      </div>
      {/* Header */}
      <div className="flex items-start gap-2 px-4 py-3 border-b border-[var(--color-border-default)]">
        {headerIcon}
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
            {nodeId.split("/").pop()}
          </p>
          <p className="mt-0.5 font-mono text-caption text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
            <SlashBreaks text={data.fullPath} />
          </p>
        </div>
        <button
          onClick={onClose}
          aria-label="Close inspector"
          className="p-1 rounded hover:bg-[var(--color-bg-elevated)] transition-colors shrink-0"
        >
          <X className="h-4 w-4 text-[var(--color-text-tertiary)]" />
        </button>
      </div>

      <ScrollArea className="flex-1">
        <div className="p-4 space-y-4">
          {isMod ? (
            <ModuleMetadata data={data as ModuleNodeData} inDegree={inDegree} outDegree={outDegree} />
          ) : (
            <FileMetadata
              data={data as FileNodeData}
              pagerankPct={pagerankPct}
              betweennessPct={betweennessPct}
              inDegree={inDegree}
              outDegree={outDegree}
              communityLabel={communityLabel}
              communityColor={communityFamily((data as FileNodeData).communityId).hub}
            />
          )}

          {/* Neighbors */}
          {neighbors.length > 0 && (
            <div className="border-t border-[var(--color-border-default)] pt-3">
              <p className="text-xs font-medium text-[var(--color-text-tertiary)] uppercase tracking-wider mb-2">
                {isMod ? "Connected Modules" : "Neighbors"} ({neighbors.length})
              </p>
              <div className="space-y-0.5 max-h-48 overflow-y-auto">
                {neighbors.map((n) => (
                  <button
                    key={n.id}
                    onClick={() => onNavigateToNode(n.id)}
                    className="w-full text-left flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-[var(--color-bg-elevated)] transition-colors group"
                  >
                    <span
                      className="w-0.5 h-5 rounded-full shrink-0"
                      style={{ background: communityFamily(n.communityId).hub }}
                    />
                    <div className="min-w-0 flex-1">
                      <p className="text-xs font-mono text-[var(--color-text-secondary)] group-hover:text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                        {n.label}
                      </p>
                    </div>
                    <span className="text-caption text-[var(--color-text-tertiary)] shrink-0">
                      {n.direction === "importer" ? "uses this" : "used"}
                      {n.edgeCount > 1 && (
                        <span className="tabular-nums"> · {n.edgeCount}</span>
                      )}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </ScrollArea>

      {onEgoDepthChange && (
        <div className="px-4 py-3 border-t border-[var(--color-border-default)]">
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-caption font-medium text-[var(--color-text-secondary)]">
              Ego Graph
            </span>
            {egoDepth != null && egoDepth > 0 && egoVisibleCount != null && (
              <span className="text-caption text-[var(--color-text-tertiary)] tabular-nums">
                {egoVisibleCount} nodes
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <span className="text-caption text-[var(--color-text-tertiary)] w-4 text-right tabular-nums">
              {egoDepth ?? 0}
            </span>
            <input
              type="range"
              min={0}
              max={5}
              value={egoDepth ?? 0}
              onChange={(e) => onEgoDepthChange(parseInt(e.target.value, 10))}
              className="flex-1 h-1 accent-[var(--color-text-secondary)] cursor-pointer"
              aria-label="Ego graph depth"
            />
            <span className="text-caption text-[var(--color-text-tertiary)]">5</span>
          </div>
          <p className="text-caption text-[var(--color-text-tertiary)] mt-1">
            {(egoDepth ?? 0) === 0
              ? "Slide to filter by hop distance"
              : `Showing nodes within ${egoDepth} hop${egoDepth === 1 ? "" : "s"}`}
          </p>
        </div>
      )}

      {/* One action, the rest as links. */}
      <div className="flex flex-col items-start gap-2.5 border-t border-[var(--color-border-default)] px-4 py-3">
        {!isMod && filePageHref && (
          <Button asChild variant="outline" size="sm">
            <a href={filePageHref}>Open file page</a>
          </Button>
        )}
        {isMod && onExpandModule && (
          <Button variant="outline" size="sm" onClick={onExpandModule}>
            {isModuleExpanded ? "Collapse module" : "Expand module"}
          </Button>
        )}
        <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs empty:hidden">
          {onViewDocs && <PanelLink onClick={onViewDocs}>Docs</PanelLink>}
          {!isMod && onViewSymbols && <PanelLink onClick={onViewSymbols}>Symbols</PanelLink>}
          {!isMod && healthHref && <PanelLink href={healthHref}>Health</PanelLink>}
          {!isMod && historyHref && <PanelLink href={historyHref}>History</PanelLink>}
          {!isMod && decisionsHref && data.hasDecision && <PanelLink href={decisionsHref}>Decisions</PanelLink>}
          {!isMod && deadCodeHref && data.isDead && <PanelLink href={deadCodeHref}>Dead code</PanelLink>}
          {onFindPath && <PanelLink onClick={onFindPath}>Find path</PanelLink>}
          {!isMod && onShowEgoGraph && <PanelLink onClick={onShowEgoGraph}>Ego graph</PanelLink>}
        </div>
      </div>
    </div>
  );
});

function PanelLink({
  href,
  onClick,
  children,
}: {
  href?: string;
  onClick?: () => void;
  children: ReactNode;
}) {
  const cls = `${ACTION_LINK} rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]`;
  return href ? (
    <a href={href} className={cls}>
      {children}
    </a>
  ) : (
    <button type="button" onClick={onClick} className={cls}>
      {children}
    </button>
  );
}

/** What is out of the ordinary about the selection, in grey words. Nothing to say prints nothing. */
function Notes({ notes }: { notes: (string | false)[] }) {
  const said = notes.filter(Boolean);
  if (said.length === 0) return null;
  return <p className="pt-1 text-xs text-[var(--color-text-tertiary)]">{said.join(" · ")}</p>;
}

function FileMetadata({
  data,
  pagerankPct,
  betweennessPct,
  inDegree,
  outDegree,
  communityLabel,
  communityColor,
}: {
  data: FileNodeData;
  pagerankPct: number;
  betweennessPct: number;
  inDegree: number;
  outDegree: number;
  communityLabel?: string | undefined;
  communityColor: string;
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Language</span>
        <span className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full" style={{ background: languageColor(data.language) }} />
          <span className="font-medium text-[var(--color-text-primary)] capitalize">{data.language}</span>
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Symbols</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          {formatNumber(data.symbolCount)}
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Pagerank</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          Top {topPercent(pagerankPct)}%
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Betweenness</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          Top {topPercent(betweennessPct)}%
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Community</span>
        <span className="flex items-center gap-1.5">
          <span
            className="w-2 h-2 rounded-full"
            style={{ background: communityColor }}
          />
          <span className="font-medium text-[var(--color-text-primary)]">
            {communityLabel ?? `#${data.communityId}`}
          </span>
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Degree</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums flex items-center gap-2">
          <span className="flex items-center gap-0.5" title="In-degree (files that depend on it)">
            <ArrowDownToLine className="w-3 h-3 text-[var(--color-text-tertiary)]" />{inDegree}
          </span>
          <span className="flex items-center gap-0.5" title="Out-degree (files it depends on)">
            <ArrowUpFromLine className="w-3 h-3 text-[var(--color-text-tertiary)]" />{outDegree}
          </span>
        </span>
      </div>

      <Notes notes={[data.isEntryPoint && "Entry point", data.isTest && "Test", !data.hasDoc && "No docs"]} />
    </div>
  );
}

function ModuleMetadata({
  data,
  inDegree,
  outDegree,
}: {
  data: ModuleNodeData;
  inDegree: number;
  outDegree: number;
}) {
  const hotspots = data.hotspotCount ?? 0;
  const dead = data.deadCount ?? 0;
  const docPct = Math.round((data.docCoveragePct ?? 0) * 100);
  const docColor = docPct >= 70 ? "var(--color-success)" : docPct >= 30 ? "var(--color-warning)" : "var(--color-error)";

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Files</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          {formatNumber(data.fileCount)}
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Symbols</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          {formatNumber(data.symbolCount)}
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Avg Pagerank</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums">
          {data.avgPagerank.toFixed(4)}
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Doc Coverage</span>
        <span className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full" style={{ background: docColor }} />
          <span className="font-medium text-[var(--color-text-primary)] tabular-nums">{docPct}%</span>
        </span>
      </div>

      <div className="flex items-center justify-between text-xs">
        <span className="text-[var(--color-text-tertiary)]">Connections</span>
        <span className="font-medium text-[var(--color-text-primary)] tabular-nums flex items-center gap-2">
          <span className="flex items-center gap-0.5" title="Depends on this">
            <ArrowDownToLine className="w-3 h-3 text-[var(--color-text-tertiary)]" />{inDegree}
          </span>
          <span className="flex items-center gap-0.5" title="This depends on">
            <ArrowUpFromLine className="w-3 h-3 text-[var(--color-text-tertiary)]" />{outDegree}
          </span>
        </span>
      </div>

      {data.primaryOwner && (
        <div className="flex items-center justify-between text-xs">
          <span className="text-[var(--color-text-tertiary)]">Owner</span>
          <span className="font-medium text-[var(--color-text-primary)] truncate max-w-[60%]" title={data.primaryOwner}>
            {data.primaryOwner}
          </span>
        </div>
      )}

      <Notes
        notes={[
          hotspots > 0 && `${hotspots} hotspot${hotspots === 1 ? "" : "s"}`,
          dead > 0 && `${dead} dead`,
          data.hasDecision === true && "Decision",
        ]}
      />
    </div>
  );
}
