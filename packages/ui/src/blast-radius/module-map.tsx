"use client";

/**
 * The map of where a change reaches: modules in columns by import distance,
 * joined by lines as thick as the reach that goes their way. Below the width
 * the columns need it is an indented tree of the same links. The model and the
 * layout are pure (`module-map-model`, `module-map-layout`); this measures,
 * draws and handles the pointer and the keys.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { count } from "./review-status";
import { DIM, INK, NameBreaks } from "./review-parts";
import {
  COLUMN_FOLD,
  distanceWords,
  litBy,
  treeOf,
  type MapNode,
  type MapView,
  type TreeRow,
} from "./module-map-model";
import { dotsOf, layoutMap, nodeWidthFor, thickness, type NodeSize } from "./module-map-layout";

const LINE = "var(--color-node-neutral)";
/** Until the box is measured (and where nothing has a size), the width of an ordinary page. */
const DEFAULT_WIDTH = 1100;
const TREE_INDENT = 22;
const DRAW_IN = "motion-safe:[animation:review-map-draw_.55s_ease-out_both]";

export const MAP_DOT = {
  changed: "var(--color-text-primary)",
  reached: "color-mix(in srgb, var(--color-text-tertiary) 70%, var(--color-bg-root))",
  poor: "var(--color-error)",
};

/** The element's width, kept current; the default where it has none. */
function useWidth(ref: RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setWidth(el.clientWidth || DEFAULT_WIDTH);
    read();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(read);
    watch.observe(el);
    return () => watch.disconnect();
  }, [ref]);
  return width;
}

const sameSizes = (a: ReadonlyMap<string, NodeSize>, b: ReadonlyMap<string, NodeSize>) =>
  a.size === b.size && [...a].every(([id, s]) => b.get(id)?.height === s.height && b.get(id)?.rail === s.rail);

/** Each drawn node's height and where its rail sits, read after layout: a long name wraps. */
function useSizes(ref: RefObject<HTMLElement | null>, view: MapView, nodeWidth: number | null) {
  const [sizes, setSizes] = useState<ReadonlyMap<string, NodeSize>>(() => new Map());
  const read = useCallback(() => {
    const next = new Map<string, NodeSize>();
    for (const el of ref.current?.querySelectorAll<HTMLElement>("[data-node]") ?? []) {
      const rail = el.querySelector<HTMLElement>("[data-rail]");
      if (el.offsetHeight > 0 && rail) next.set(el.dataset.node!, { height: el.offsetHeight, rail: rail.offsetTop + 1 });
    }
    setSizes((now) => (sameSizes(now, next) ? now : next));
  }, [ref]);
  useLayoutEffect(() => {
    if (nodeWidth !== null) read();
  }, [read, view, nodeWidth]);
  // A web font that lands later changes how names wrap.
  useEffect(() => {
    let live = true;
    void document.fonts?.ready.then(() => live && read());
    return () => {
      live = false;
    };
  }, [read]);
  return sizes;
}

function Dots({ node, width }: { node: MapNode; width: number }) {
  const field = useMemo(() => dotsOf(node, width), [node, width]);
  return (
    <svg width={field.width} height={field.height} className="block shrink-0" aria-hidden>
      {(["changed", "reached", "poor"] as const).map(
        (kind) => field[kind] && <path key={kind} d={field[kind]} stroke={MAP_DOT[kind]} strokeWidth={5} strokeLinecap="round" fill="none" />,
      )}
    </svg>
  );
}

function NodeFigures({ node }: { node: MapNode }) {
  const changed = node.changed.length;
  const reached = node.reached.length;
  return (
    <>
      <span>
        {changed > 0 && <span className={INK}>{formatNumber(changed)} changed</span>}
        {changed > 0 && reached > 0 && ", "}
        {reached > 0 && (changed > 0 ? `${formatNumber(reached)} more reached` : count(reached, "file"))}
      </span>
      {node.poor > 0 && <span className="text-[var(--color-error)]">{formatNumber(node.poor)} in poor health</span>}
    </>
  );
}

/** A node said whole: a wrapped name and loose figures read badly one by one. */
function nodeWords(node: MapNode): string {
  const [changed, reached] = [node.changed.length, node.reached.length];
  const parts = [
    changed > 0 ? `${formatNumber(changed)} changed` : "",
    reached > 0 ? (changed > 0 ? `${formatNumber(reached)} more reached` : count(reached, "file")) : "",
    node.poor > 0 ? `${formatNumber(node.poor)} in poor health` : "",
    node.distance > 0 ? distanceWords(node.distance) : "",
  ];
  return `${node.label}: ${parts.filter(Boolean).join(", ")}`;
}

interface NodeState {
  lit: boolean;
  dim: boolean;
  chosen: boolean;
}

interface NodeHandlers {
  onPoint: (id: string | null) => void;
  onPick: (node: MapNode) => void;
  onKey: (event: KeyboardEvent<HTMLButtonElement>, node: MapNode) => void;
  onFocusNode: (id: string) => void;
}

function Node({
  node,
  state,
  style,
  dotsWidth,
  tabbable,
  tree,
  on,
}: {
  node: MapNode;
  state: NodeState;
  style?: CSSProperties | undefined;
  dotsWidth: number;
  tabbable: boolean;
  tree: boolean;
  on: NodeHandlers;
}) {
  return (
    <button
      type="button"
      data-node={node.id}
      aria-label={nodeWords(node)}
      {...(node.folded ? { "aria-expanded": false } : { "aria-pressed": state.chosen })}
      tabIndex={tabbable ? 0 : -1}
      style={style}
      onPointerEnter={(e) => e.pointerType !== "touch" && on.onPoint(node.id)}
      onPointerLeave={() => on.onPoint(null)}
      onFocus={(e) => {
        on.onFocusNode(node.id);
        if (e.currentTarget.matches(":focus-visible")) on.onPoint(node.id);
      }}
      onBlur={() => on.onPoint(null)}
      onClick={() => on.onPick(node)}
      onKeyDown={(e) => on.onKey(e, node)}
      className={cn(
        "group block rounded-sm text-left transition-opacity duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] focus-visible:ring-offset-4 focus-visible:ring-offset-[var(--color-bg-root)]",
        tree ? "relative mt-3.5 w-full" : "absolute bg-[var(--color-bg-root)]",
        state.dim && "opacity-[.26]",
      )}
    >
      <span
        className={cn(
          "block pb-[5px] text-[15px] font-medium leading-5 [overflow-wrap:break-word]",
          state.chosen ? "text-[var(--color-accent-secondary)]" : INK,
        )}
      >
        <NameBreaks text={node.label} />
      </span>
      <span
        data-rail
        className={cn(
          "block h-0.5 transition-colors duration-150 motion-reduce:transition-none",
          state.chosen
            ? "bg-[var(--color-accent-secondary)]"
            : state.lit
              ? "bg-[var(--color-text-primary)]"
              : "bg-[var(--color-node-neutral)] group-hover:bg-[var(--color-text-primary)]",
        )}
      />
      <span className={cn("flex flex-wrap items-center gap-x-2.5 gap-y-px pt-1.5 text-xs leading-[18px]", DIM)}>
        <Dots node={node} width={dotsWidth} />
        <NodeFigures node={node} />
        {tree && node.distance > 0 && <span>{distanceWords(node.distance)}</span>}
      </span>
    </button>
  );
}

/** The nodes in reading order, left to right and top to bottom, for the arrow keys. */
function neighbour(view: MapView, tops: ReadonlyMap<string, number> | null, order: string[], id: string, key: string): string | undefined {
  const back = key === "ArrowUp" || key === "ArrowLeft";
  if (!tops) return order[order.indexOf(id) + (back ? -1 : 1)];
  const at = view.nodes.find((n) => n.id === id)!;
  const top = (n: MapNode) => tops.get(n.id) ?? 0;
  if (key === "ArrowUp" || key === "ArrowDown") {
    const column = view.nodes.filter((n) => n.column === at.column).sort((a, b) => top(a) - top(b));
    return column[column.indexOf(at) + (back ? -1 : 1)]?.id;
  }
  const next = view.nodes.filter((n) => n.column === at.column + (back ? -1 : 1));
  return next.sort((a, b) => Math.abs(top(a) - top(at)) - Math.abs(top(b) - top(at)))[0]?.id;
}

const ARROWS = new Set(["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]);

export interface ModuleMapProps {
  view: MapView;
  chosen: string | null;
  onChoose: (id: string | null) => void;
  /** A "N more modules" node was picked: open the column at this distance. */
  onOpenColumn: (distance: number) => void;
  /** How the lines read, under the map; the tree draws none, so it leaves this out. */
  linesNote?: ReactNode;
}

/** Where focus goes once a column opens: its first module that was folded. */
function useFocusAfterOpen(ref: RefObject<HTMLElement | null>, view: MapView) {
  const opened = useRef<number | null>(null);
  useEffect(() => {
    if (opened.current === null) return;
    const first = view.nodes.filter((n) => n.distance === opened.current)[COLUMN_FOLD - 1];
    opened.current = null;
    if (first) nodeIn(ref.current, first.id)?.focus();
  }, [ref, view]);
  return opened;
}

export function nodeIn(root: HTMLElement | null, id: string): HTMLElement | undefined {
  return [...(root?.querySelectorAll<HTMLElement>("[data-node]") ?? [])].find((el) => el.dataset.node === id);
}

export function ModuleMap({ view, chosen, onChoose, onOpenColumn, linesNote }: ModuleMapProps) {
  const ref = useRef<HTMLDivElement>(null);
  const width = useWidth(ref);
  const nodeWidth = nodeWidthFor(width, view.distances.length);
  const sizes = useSizes(ref, view, nodeWidth);
  const layout = useMemo(
    () => (nodeWidth === null ? null : layoutMap(view, width, nodeWidth, sizes)),
    [view, width, nodeWidth, sizes],
  );
  const tree = useMemo(() => (nodeWidth === null ? treeOf(view) : null), [view, nodeWidth]);
  const [pointed, setPointed] = useState<string | null>(null);
  const [focused, setFocused] = useState<string | null>(null);
  const opened = useFocusAfterOpen(ref, view);

  const known = (id: string | null) => (id !== null && view.nodes.some((n) => n.id === id) ? id : null);
  const at = known(pointed) ?? known(chosen);
  const lit = useMemo(() => (at === null ? null : litBy(view, at)), [view, at]);
  const tabStop = known(focused) ?? known(chosen) ?? view.nodes[0]?.id;

  const on: NodeHandlers = {
    onPoint: setPointed,
    onFocusNode: setFocused,
    onPick: (node) => {
      if (!node.folded) return onChoose(chosen === node.id ? null : node.id);
      opened.current = node.distance;
      onOpenColumn(node.distance);
    },
    onKey: (e, node) => {
      if (e.key === "Escape" && chosen !== null) return onChoose(null);
      if (!ARROWS.has(e.key)) return;
      e.preventDefault();
      const order = [...(ref.current?.querySelectorAll<HTMLElement>("[data-node]") ?? [])].map((el) => el.dataset.node!);
      const to = neighbour(view, layout?.tops ?? null, order, node.id, e.key);
      if (to !== undefined) nodeIn(ref.current, to)?.focus();
    },
  };
  const nodeProps = (node: MapNode) => ({
    node,
    on,
    tabbable: node.id === tabStop,
    state: { lit: lit?.nodes.has(node.id) ?? false, dim: lit !== null && !lit.nodes.has(node.id), chosen: node.id === chosen },
  });

  return (
    <>
      <div
        ref={ref}
        role="group"
        aria-label="Modules this change reaches, by import distance"
        className="relative mt-6 min-w-0"
        style={layout ? { height: layout.height } : undefined}
      >
        {layout && nodeWidth !== null && (
          <>
            <svg className="pointer-events-none absolute inset-0 overflow-visible" width={width} height={layout.height} fill="none" aria-hidden>
              {view.drawn.map((l) => (
                <path
                  key={l.key}
                  d={layout.paths.get(l.key)}
                  pathLength={1}
                  strokeDasharray={1}
                  stroke={LINE}
                  strokeWidth={thickness(l.flow)}
                  className={cn("transition-opacity duration-150 motion-reduce:transition-none", DRAW_IN)}
                  style={{ strokeOpacity: lit ? 0.25 : 1, animationDelay: `${(view.nodes.find((n) => n.id === l.from)?.column ?? 0) * 0.28}s` }}
                />
              ))}
              {lit?.links.map((l) => (
                <path
                  key={l.key}
                  d={layout.paths.get(l.key)}
                  stroke="var(--color-text-primary)"
                  strokeWidth={thickness(l.flow)}
                  strokeOpacity={l.flow > 30 ? 0.5 : 0.85}
                />
              ))}
            </svg>
            {view.distances.map((d, c) => (
              <div
                key={d}
                aria-hidden
                style={{ left: layout.columns[c] }}
                className={cn("absolute top-0 whitespace-nowrap font-mono text-[10px] uppercase leading-[1.4] tracking-[0.1em]", DIM)}
              >
                {distanceWords(d)}
              </div>
            ))}
            {view.nodes.map((n) => (
              <Node
                key={n.id}
                {...nodeProps(n)}
                tree={false}
                dotsWidth={nodeWidth}
                style={{ left: layout.columns[n.column], top: layout.tops.get(n.id), width: nodeWidth }}
              />
            ))}
          </>
        )}
        {tree && tree.map((row) => <Branch key={row.node.id} row={row} level={0} width={width} nodeProps={nodeProps} />)}
      </div>
      {layout && linesNote}
    </>
  );
}

/** One module and, indented under it, the ones it is the busiest way into. */
function Branch({
  row,
  level,
  width,
  nodeProps,
}: {
  row: TreeRow;
  level: number;
  width: number;
  nodeProps: (node: MapNode) => { node: MapNode; on: NodeHandlers; tabbable: boolean; state: NodeState };
}) {
  return (
    <div className="relative">
      <Node {...nodeProps(row.node)} tree dotsWidth={Math.min(300, Math.max(60, width - level * TREE_INDENT))} />
      {row.children.length > 0 && (
        <div className="relative" style={{ paddingLeft: TREE_INDENT }}>
          {row.children.map((child, i) => (
            <div key={child.node.id} className="relative">
              {/* The branch: down from the parent's rail, then across to this one. */}
              <span
                aria-hidden
                className="absolute -left-[15px] -top-3.5 h-10 w-[13px] rounded-bl-lg border-b border-l"
                style={{ borderColor: LINE }}
              />
              {i < row.children.length - 1 && (
                <span aria-hidden className="absolute -top-3.5 bottom-0 -left-[15px] border-l" style={{ borderColor: LINE }} />
              )}
              <Branch row={child} level={level + 1} width={width} nodeProps={nodeProps} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
