/**
 * Where each module and line of the map goes. Pure: node heights are measured
 * by the component and passed in, because a long name wraps.
 */

import { isWeak, type FileMarks } from "./blast-map-model";
import type { MapLink, MapNode, MapView } from "./module-map-model";

const COLUMN_GAP = 84;
const NODE_MAX = 230;
/** A narrower column cuts names into pieces: below it the map becomes a tree. */
const NODE_MIN = 130;
const MAP_MIN = 700;
/** Room above the nodes for the column titles. */
export const MAP_TOP = 30;
const NODE_GAP = 22;
const LANE_GAP = 14;
/** How often the columns are sorted by their neighbours; more passes change nothing on real maps. */
const SORT_PASSES = 4;

export interface NodeSize {
  height: number;
  /** From the node's top to its rail, where lines meet it. */
  rail: number;
}

export interface MapLayout {
  height: number;
  nodeWidth: number;
  /** Each column's left edge. */
  columns: number[];
  /** Each node's top, by id. */
  tops: Map<string, number>;
  /** Each link's path, by key. */
  paths: Map<string, string>;
}

/** A line's thickness for the files that go its way. */
export function thickness(flow: number): number {
  return Math.max(1.5, Math.min(20, 1.6 * Math.sqrt(flow)));
}

/** The width of a node, or null when the columns do not fit and the tree is drawn. */
export function nodeWidthFor(width: number, columns: number): number | null {
  if (width < MAP_MIN) return null;
  if (columns <= 1) return Math.min(NODE_MAX * 2, width);
  const fit = Math.min(NODE_MAX, Math.floor((width - (columns - 1) * COLUMN_GAP) / columns));
  return fit < NODE_MIN ? null : fit;
}

/** Something that takes room in a column: a node, or the lane a long line passes through. */
interface Item {
  column: number;
  height: number;
  rail: number;
  lane: boolean;
  y: number;
}

type Pull = Map<Item, { at: Item; flow: number }[]>;

function pull(map: Pull, item: Item, at: Item, flow: number): void {
  const list = map.get(item);
  if (list) list.push({ at, flow });
  else map.set(item, [{ at, flow }]);
}

/** The height a node wants its rail at: the mean of what it is joined to, thick lines counting more. */
function wanted(item: Item, pulls: Pull): number | null {
  const list = pulls.get(item);
  if (!list) return null;
  let sum = 0;
  let weight = 0;
  for (const { at, flow } of list) {
    const w = Math.sqrt(flow);
    sum += (at.y + at.rail) * w;
    weight += w;
  }
  return weight > 0 ? sum / weight : null;
}

const gapAfter = (item: Item, next: Item | undefined) => (item.lane || next?.lane ? LANE_GAP : NODE_GAP);

/** Stacks a column from the top and returns its height. */
function stack(items: Item[]): number {
  let y = 0;
  items.forEach((item, i) => {
    item.y = y;
    y += item.height + (i < items.length - 1 ? gapAfter(item, items[i + 1]) : 0);
  });
  return y;
}

function sortBy(items: Item[], pulls: Pull): void {
  const key = new Map(items.map((item) => [item, wanted(item, pulls) ?? item.y + item.rail]));
  items.sort((a, b) => key.get(a)! - key.get(b)!);
  stack(items);
}

/** Moves each column, and in a short one each node, next to what feeds it, keeping order and gaps. */
function settle(columns: Item[][], into: Pull): number {
  const heights = columns.map(stack);
  const height = Math.max(...heights, 60);
  columns.forEach((items, c) => {
    const room = height - heights[c]!;
    const offs = c === 0 ? [] : items.flatMap((i) => (into.has(i) ? [wanted(i, into)! - i.y - i.rail] : []));
    const mean = offs.length > 0 ? offs.reduce((a, b) => a + b, 0) / offs.length : room / 2;
    const shift = Math.max(0, Math.min(room, mean));
    for (const item of items) item.y += shift;
    if (c === 0 || heights[c]! > height * 0.7) return;
    // What is left below an item, so sliding one down never pushes the last past the end.
    let below = heights[c]!;
    let floor = 0;
    items.forEach((item, i) => {
      const want = wanted(item, into);
      item.y = Math.max(floor, Math.min(want === null ? item.y : want - item.rail, height - below));
      const used = item.height + (i < items.length - 1 ? gapAfter(item, items[i + 1]) : 0);
      floor = item.y + used;
      below -= used;
    });
  });
  return height;
}

const curve = (x0: number, y0: number, x1: number, y1: number) => {
  const half = (x1 - x0) / 2;
  return `C${x0 + half} ${y0} ${x1 - half} ${y1} ${x1} ${y1}`;
};

export function layoutMap(view: MapView, width: number, nodeWidth: number, sizes: ReadonlyMap<string, NodeSize>): MapLayout {
  const count = view.distances.length;
  const step = count > 1 ? (width - nodeWidth) / (count - 1) : 0;
  const x = (column: number) => column * step;
  const columns: Item[][] = view.distances.map(() => []);
  const items = new Map<string, Item>();
  for (const n of view.nodes) {
    const { height, rail } = sizes.get(n.id) ?? { height: 56, rail: 26 };
    const item: Item = { column: n.column, height, rail, lane: false, y: 0 };
    items.set(n.id, item);
    columns[n.column]!.push(item);
  }

  // A line that skips a column gets its own lane through it, so it never runs behind a name.
  const into: Pull = new Map();
  const outOf: Pull = new Map();
  const stops = new Map<string, Item[]>();
  for (const l of view.drawn) {
    const from = items.get(l.from)!;
    const to = items.get(l.to)!;
    const way = [from];
    for (let c = from.column + 1; c < to.column; c++) {
      const half = thickness(l.flow) / 2 + 2;
      const lane: Item = { column: c, height: half * 2, rail: half, lane: true, y: 0 };
      columns[c]!.push(lane);
      way.push(lane);
    }
    way.push(to);
    stops.set(l.key, way);
    for (let i = 1; i < way.length; i++) {
      pull(into, way[i]!, way[i - 1]!, l.flow);
      pull(outOf, way[i - 1]!, way[i]!, l.flow);
    }
  }

  columns.forEach(stack);
  for (let pass = 0; pass < SORT_PASSES; pass++) {
    for (let c = count - 2; c >= 0; c--) sortBy(columns[c]!, outOf);
    for (let c = 1; c < count; c++) sortBy(columns[c]!, into);
  }
  const height = settle(columns, into);

  const line = (item: Item) => MAP_TOP + item.y + item.rail;
  const along = (way: Item[]) => {
    let d = `M${x(way[0]!.column) + nodeWidth} ${line(way[0]!)}`;
    for (let i = 1; i < way.length; i++) {
      const at = way[i]!;
      d += curve(x(at.column - 1) + nodeWidth, line(way[i - 1]!), x(at.column), line(at));
      if (at.lane) d += `L${x(at.column) + nodeWidth} ${line(at)}`;
    }
    return d;
  };
  /** A link not drawn at rest: forward past columns, back, or beside its own column. */
  const direct = (l: MapLink) => {
    const [a, b] = [items.get(l.from)!, items.get(l.to)!];
    const [ay, by] = [line(a), line(b)];
    if (a.column < b.column) return `M${x(a.column) + nodeWidth} ${ay}${curve(x(a.column) + nodeWidth, ay, x(b.column), by)}`;
    if (a.column > b.column) return `M${x(a.column)} ${ay}${curve(x(a.column), ay, x(b.column) + nodeWidth, by)}`;
    // The last column has no room on its right, so its loops bend left.
    const last = a.column === count - 1 && count > 1;
    const edge = last ? x(a.column) : x(a.column) + nodeWidth;
    const bend = last ? edge - 34 : edge + 34;
    return `M${edge} ${ay}C${bend} ${ay} ${bend} ${by} ${edge} ${by}`;
  };
  const paths = new Map<string, string>();
  for (const l of view.links) paths.set(l.key, stops.has(l.key) ? along(stops.get(l.key)!) : direct(l));
  return {
    height: MAP_TOP + height + 4,
    nodeWidth,
    columns: view.distances.map((_, c) => x(c)),
    tops: new Map([...items].map(([id, item]) => [id, MAP_TOP + item.y])),
    paths,
  };
}

const DOT = 5;
const DOT_STEP = 7;
/** Past this many files the dots stop adding anything; the count beside them stays whole. */
export const DOTS_MAX = 600;

export interface DotField {
  width: number;
  height: number;
  /** One path per colour, a zero-length segment per file: a round cap draws the dot. */
  changed: string;
  reached: string;
  poor: string;
}

/** A dot per file, changed ones in their own rows first, poor health leading each. */
export function dotsOf(node: Pick<MapNode, "changed" | "reached">, width: number): DotField {
  const perRow = Math.max(1, Math.floor((width + DOT_STEP - DOT) / DOT_STEP));
  const out: DotField = { width: 0, height: 0, changed: "", reached: "", poor: "" };
  const rows = (files: FileMarks[], kind: "changed" | "reached", top: number): number => {
    if (files.length === 0) return top;
    const poor = files.filter(isWeak).length;
    const shown = Math.min(files.length, DOTS_MAX);
    for (let i = 0; i < shown; i++) {
      const cx = (i % perRow) * DOT_STEP + DOT / 2;
      const cy = top + Math.floor(i / perRow) * DOT_STEP + DOT / 2;
      out[i < poor ? "poor" : kind] += `M${cx} ${cy}h0`;
      out.width = Math.max(out.width, cx + DOT / 2);
      out.height = cy + DOT / 2;
    }
    return top + Math.ceil(shown / perRow) * DOT_STEP + 3;
  };
  rows(node.reached, "reached", rows(node.changed, "changed", 0));
  return out;
}
