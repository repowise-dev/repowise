/**
 * Where a change reaches, module by module: one node per module, in the column
 * where the change first reaches it, and one link per pair of modules a file is
 * reached through. The index names one import per reached file, on a shortest
 * path back to the change, so a link is a way the change gets there, never the
 * only one. Pure and deterministic; `module-map-layout.ts` places it.
 *
 * Tests are never on it: a test that imports the change is a test to run, and
 * `readReach` already keeps those apart.
 */

import { formatNumber } from "../lib/format";
import { isWeak, type FileMarks, type Reach, type ReachedFile } from "./blast-map-model";
import { moduleOf } from "./module-names";

/** A column with more modules than this folds the smallest into one "N more modules". */
export const COLUMN_FOLD = 9;
/** Above this many links the map draws one per module, the busiest way into it. */
const ALL_LINKS = 12;
/** A single file is named as the way in when at least this many files, and this share, pass through it. */
const GATE_FILES = 10;
const GATE_SHARE = 0.4;

export interface MapModule {
  id: string;
  /** The name to show; the id is longer. */
  label: string;
  /** Imports between the change and the module's nearest file; 0 when the change is in it. */
  distance: number;
  changed: FileMarks[];
  reached: ReachedFile[];
  /** Files in poor health, changed and reached. */
  poor: number;
}

export interface MapLink {
  key: string;
  from: string;
  to: string;
  /** Files at the `to` end whose shortest path back leads straight to the `from` end. */
  files: number;
  /** Every file whose way back to the change runs over this link, once each. */
  over: ReadonlySet<string>;
  /** How many those are: the line's thickness. */
  flow: number;
}

export interface ModuleMap {
  modules: MapModule[];
  links: MapLink[];
  /**
   * Modules whose changed files add no other file to the map: named under it, not
   * drawn. Not "nothing imports them": a file that does may be reached another way.
   */
  idle: MapModule[];
  /** Reached files whose shortest path goes straight through a test: no line leads to them. */
  throughTests: ReadonlySet<string>;
  /** The one file most of the shortest paths pass through, when there is one. */
  gate: { path: string; files: number } | null;
}

/**
 * The source files on a file's way back to the change, nearest first, itself
 * included. The way goes on through a test, which is on no map. Guarded
 * against a cycle in the data.
 */
function wayBack(file: ReachedFile, byPath: ReadonlyMap<string, ReachedFile>, testVia: Reach["testVia"]): ReachedFile[] {
  const way = [file];
  const seen = new Set([file.path]);
  for (let via = file.via; via && !seen.has(via); ) {
    seen.add(via);
    const next = byPath.get(via);
    if (next) way.push(next);
    via = next ? next.via : (testVia.get(via) ?? null);
  }
  return way;
}

function linkModules(files: ReachedFile[], ways: ReachedFile[][], known: ReadonlyMap<string, MapModule>, testVia: Reach["testVia"]): MapLink[] {
  const links = new Map<string, Omit<MapLink, "over" | "flow">>();
  const keyOf = (f: ReachedFile) => (f.via && !testVia.has(f.via) ? `${moduleOf(f.via)}>${f.module}` : "");
  for (const f of files) {
    // A test can share a module with source files, but it is no way in from that module.
    if (!f.via || testVia.has(f.via)) continue;
    const from = moduleOf(f.via);
    if (from === f.module || !known.has(from)) continue;
    const key = keyOf(f);
    const link = links.get(key) ?? { key, from, to: f.module, files: 0 };
    link.files += 1;
    links.set(key, link);
  }
  const over = new Map([...links.keys()].map((key) => [key, new Set<string>()]));
  for (const way of ways) for (const step of way) over.get(keyOf(step))?.add(way[0]!.path);
  return [...links.values()].map((l) => ({ ...l, over: over.get(l.key)!, flow: over.get(l.key)!.size }));
}

/** The file one import from the change that most files pass through. */
function findGate(files: ReachedFile[], ways: ReachedFile[][]): ModuleMap["gate"] {
  const through = new Map<string, number>();
  for (const way of ways) {
    const first = way.at(-1)!.path;
    through.set(first, (through.get(first) ?? 0) + 1);
  }
  const [path, count] = [...through].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0] ?? ["", 0];
  return count >= GATE_FILES && count / files.length >= GATE_SHARE ? { path, files: count } : null;
}

export function buildModuleMap(reach: Reach): ModuleMap {
  const byId = new Map<string, MapModule>();
  const at = (id: string): MapModule => {
    const found = byId.get(id) ?? { id, label: reach.labels.get(id) ?? id, distance: Infinity, changed: [], reached: [], poor: 0 };
    byId.set(id, found);
    return found;
  };
  for (const c of reach.changed) {
    if (c.isTest) continue;
    const m = at(moduleOf(c.path));
    m.distance = 0;
    m.changed.push(c);
  }
  for (const f of reach.files) {
    const m = at(f.module);
    m.distance = Math.min(m.distance, f.depth);
    m.reached.push(f);
  }
  for (const m of byId.values()) m.poor = [...m.changed, ...m.reached].filter(isWeak).length;

  const byPath = new Map(reach.files.map((f) => [f.path, f]));
  const ways = reach.files.map((f) => wayBack(f, byPath, reach.testVia));
  const links = linkModules(reach.files, ways, byId, reach.testVia);
  const leaves = new Set(links.map((l) => l.from));
  const isIdle = (m: MapModule) => m.reached.length === 0 && !leaves.has(m.id);
  const modules = [...byId.values()];
  return {
    modules: modules.filter((m) => !isIdle(m)),
    idle: modules.filter(isIdle),
    links,
    throughTests: new Set(reach.files.filter((f) => f.via && reach.testVia.has(f.via)).map((f) => f.path)),
    gate: findGate(reach.files, ways),
  };
}

/** One thing drawn: a module, or a column's folded rest. */
export interface MapNode extends MapModule {
  /** Position of its column, 0 on the left. */
  column: number;
  /** How many modules a "N more modules" node stands for; 0 for a module. */
  folded: number;
}

export interface MapView {
  /** The distance each column stands for, left to right. */
  distances: number[];
  nodes: MapNode[];
  /** Every link between two nodes. */
  links: MapLink[];
  /** The links drawn at rest: the ones that lead away from the change. */
  drawn: MapLink[];
  /** Whether `drawn` is cut to the busiest way into each module. */
  busiestOnly: boolean;
}

const size = (m: MapModule) => m.changed.length + m.reached.length;

/** The busiest link into each node, by node id. */
function busiestInto(links: MapLink[]): Map<string, MapLink> {
  const best = new Map<string, MapLink>();
  for (const l of links) {
    const now = best.get(l.to);
    if (!now || l.flow > now.flow) best.set(l.to, l);
  }
  return best;
}

function foldRest(rest: MapModule[], distance: number, column: number): MapNode {
  return {
    id: `more:${distance}`,
    label: `${formatNumber(rest.length)} more modules`,
    distance,
    column,
    folded: rest.length,
    changed: rest.flatMap((m) => m.changed),
    reached: rest.flatMap((m) => m.reached),
    poor: rest.reduce((n, m) => n + m.poor, 0),
  };
}

/** Links between nodes once folded modules stand under one node; links inside it drop out. */
function joinLinks(links: MapLink[], nodeOf: ReadonlyMap<string, string>): MapLink[] {
  const joined = new Map<string, MapLink>();
  for (const l of links) {
    const from = nodeOf.get(l.from)!;
    const to = nodeOf.get(l.to)!;
    if (from === to) continue;
    const key = `${from}>${to}`;
    const link = joined.get(key) ?? { key, from, to, files: 0, over: new Set<string>(), flow: 0 };
    // A file's way back can run over two links that are now one: it still counts once.
    const over = new Set([...link.over, ...l.over]);
    joined.set(key, { ...link, files: link.files + l.files, over, flow: over.size });
  }
  return [...joined.values()];
}

/** The map as drawn: long columns folded, except the distances the reader *opened*. */
export function viewOf(map: ModuleMap, opened: ReadonlySet<number>): MapView {
  const distances = [...new Set(map.modules.map((m) => m.distance))].sort((a, b) => a - b);
  const nodes: MapNode[] = [];
  const nodeOf = new Map<string, string>();
  distances.forEach((distance, column) => {
    const all = map.modules
      .filter((m) => m.distance === distance)
      .sort((a, b) => size(b) - size(a) || a.id.localeCompare(b.id));
    const kept = all.length > COLUMN_FOLD && !opened.has(distance) ? COLUMN_FOLD - 1 : all.length;
    for (const m of all.slice(0, kept)) {
      nodes.push({ ...m, column, folded: 0 });
      nodeOf.set(m.id, m.id);
    }
    if (kept === all.length) return;
    const more = foldRest(all.slice(kept), distance, column);
    nodes.push(more);
    for (const m of all.slice(kept)) nodeOf.set(m.id, more.id);
  });
  const links = joinLinks(map.links, nodeOf);
  const columnOf = new Map(nodes.map((n) => [n.id, n.column]));
  const onward = links.filter((l) => columnOf.get(l.from)! < columnOf.get(l.to)!);
  const busiestOnly = onward.length > ALL_LINKS;
  return { distances, nodes, links, drawn: busiestOnly ? [...busiestInto(onward).values()] : onward, busiestOnly };
}

/** What lights up for one node: its links, the nodes at their ends, and the busiest way back to the change. */
export function litBy(view: MapView, id: string): { nodes: Set<string>; links: MapLink[] } {
  const links = new Set(view.links.filter((l) => l.from === id || l.to === id));
  const nodes = new Set([id]);
  for (const l of links) nodes.add(l.from).add(l.to);
  const into = busiestInto(view.drawn);
  // `drawn` only leads to a later column, so this ends.
  for (let l = into.get(id); l; l = into.get(l.from)) {
    links.add(l);
    nodes.add(l.from);
  }
  return { nodes, links: [...links] };
}

export interface TreeRow {
  node: MapNode;
  children: TreeRow[];
}

/** The same links as an indented tree, each node under the busiest way into it, for a narrow screen. */
export function treeOf(view: MapView): TreeRow[] {
  const into = busiestInto(view.drawn);
  const row = (node: MapNode): TreeRow => ({
    node,
    children: view.nodes
      .filter((n) => into.get(n.id)?.from === node.id)
      .sort((a, b) => into.get(b.id)!.flow - into.get(a.id)!.flow)
      .map(row),
  });
  return view.nodes.filter((n) => !into.has(n.id)).map(row);
}

export function distanceWords(distance: number): string {
  if (distance === 0) return "Changed";
  return distance === 1 ? "1 step away" : `${distance} steps away`;
}

/**
 * Where the shortest paths into a module's files come from: other modules, busiest
 * first, files in the module itself, and tests, which are on no map.
 */
export function waysInto(map: ModuleMap, module: MapModule): { ways: { id: string; files: number }[]; inside: number; tests: number } {
  const ways = map.links
    .filter((l) => l.to === module.id)
    .sort((a, b) => b.files - a.files || a.from.localeCompare(b.from))
    .map((l) => ({ id: l.from, files: l.files }));
  const tests = module.reached.filter((f) => map.throughTests.has(f.path)).length;
  const inside = module.reached.filter((f) => f.via && !map.throughTests.has(f.path) && moduleOf(f.via) === module.id).length;
  return { ways, inside, tests };
}
