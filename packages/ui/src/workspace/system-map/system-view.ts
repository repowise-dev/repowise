/**
 * The system page's model: parts (services), the links between them at run
 * time, and the systems they form, from the stored system graph. Everything
 * the page draws, lists or counts reads this one shape. Pure, no React.
 *
 * A link keeps its dependency ends (`user` depends on `provider`), because
 * "used by" and "if it changes" follow them. What is drawn follows the data:
 * a message runs from its publisher (the provider) to its reader.
 */

import type { SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";
import { edgeFamilyOf, linkWeight } from "./edge-families";

export interface SystemPart {
  id: string;
  /** The name on a box; module names such as `api` can repeat. */
  name: string;
  /** The name in running text and lists: "repo / name" where the bare name would not say which. */
  label: string;
  kind: SystemNode["kind"];
  repo: string;
  path: string | null;
  /** What it provides, by contract type; empty when the graph does not say. */
  provides: Record<string, number>;
  /** Id of the system it belongs to; its own id when it is in no group. */
  system: string;
}

export type LinkRole = "calls" | "messages" | "data";

export interface SystemLink {
  id: string;
  user: string;
  provider: string;
  role: LinkRole;
  /** The stored edges it folds: one per kind. */
  edges: SystemEdge[];
}

export interface SystemGroup {
  id: string;
  label: string;
  parts: string[];
  /** Other systems with a link into this one, and the ones it links to. */
  usedBy: Set<string>;
  uses: Set<string>;
}

export interface SystemView {
  parts: SystemPart[];
  byId: ReadonlyMap<string, SystemPart>;
  links: SystemLink[];
  /** Package imports: a build dependency, listed in words and never drawn. */
  imports: { user: string; provider: string }[];
  systems: SystemGroup[];
  systemById: ReadonlyMap<string, SystemGroup>;
  repos: number;
}

function roleOf(edge: SystemEdge): LinkRole | null {
  const family = edgeFamilyOf(edge);
  if (family === "data") return "data";
  if (family !== "runtime") return null;
  return edge.kind === "event" ? "messages" : "calls";
}

/** The name in running text and lists: "repo / name" where the bare name would not say which. */
  label: string;
  kind: SystemNode["kind"];
  repo: string;
  path: string | null;
  /** What it provides, by contract type; empty when the graph does not say. */
  provides: Record<string, number>;
  /** Id of the system it belongs to; its own id when it is in no group. */
  system: string;
}

export type LinkRole = "calls" | "messages" | "data";

export interface SystemLink {
  id: string;
  user: string;
  provider: string;
  role: LinkRole;
  /** The stored edges it folds: one per kind. */
  edges: SystemEdge[];
}

export interface SystemGroup {
  id: string;
  label: string;
  parts: string[];
  /** Other systems with a link into this one, and the ones it links to. */
  usedBy: Set<string>;
  uses: Set<string>;
}

export interface SystemView {
  parts: SystemPart[];
  byId: ReadonlyMap<string, SystemPart>;
  links: SystemLink[];
  /** Package imports: a build dependency, listed in words and never drawn. */
  imports: { user: string; provider: string }[];
  systems: SystemGroup[];
  systemById: ReadonlyMap<string, SystemGroup>;
  repos: number;
}

function roleOf(edge: SystemEdge): LinkRole | null {
  const family = edgeFamilyOf(edge);
  if (family === "data") return "data";
  if (family !== "runtime") return null;
  return edge.kind === "event" ? "messages" : "calls";
}

/** Folders that say where code is kept, not what it is. */
const PLAIN_FOLDERS = new Set(["src", "source", "app", "lib", "main", "server", "service", "code"]);

/**
 * A part's name on its box: "cartservice/src" where the folder alone would say
 * nothing. Only what is shown: dependency rules match the stored name.
 */
function shownName(n: SystemNode): string {
  if (!n.service_path || !PLAIN_FOLDERS.has(n.name.toLowerCase())) return n.name;
  return n.service_path.split("/").slice(-2).join("/");
}

/** The name in running text: with the repository when there are several, and the whole path when that is still taken. */
function labeller(nodes: readonly SystemNode[], repos: number): (n: SystemNode) => string {
  const short = (n: SystemNode) => {
    return !n.service_path || n.name === n.repo || repos === 1 ? n.name : `${n.repo} / ${n.name}`;
  };
  const seen = new Map<string, number>();
  for (const n of nodes) seen.set(short(n), (seen.get(short(n)) ?? 0) + 1);
  return (n) => {
    const label = short(n);
    if (seen.get(label) === 1 || !n.service_path) return label;
    return repos > 1 ? `${n.repo} / ${n.service_path}` : n.service_path;
  };
}

const compareText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

function buildLinks(graph: SystemGraph, known: ReadonlyMap<string, unknown>) {
  const links = new Map<string, SystemLink>();
  const imports: SystemView["imports"] = [];
  for (const edge of graph.edges) {
    const { source: user, target: provider } = edge;
    if (user === provider || !known.has(user) || !known.has(provider)) continue;
    if (edgeFamilyOf(edge) === "build") imports.push({ user, provider });
    const role = roleOf(edge);
    if (!role) continue;
    const id = `${user}->${provider}:${role}`;
    const link = links.get(id) ?? { id, user, provider, role, edges: [] };
    link.edges.push(edge);
    links.set(id, link);
  }
  return { links: [...links.values()].sort((a, b) => compareText(a.id, b.id)), imports };
}

/**
 * A system found from links carries the name of its most used part, and names
 * such as `api` repeat across repositories, so it takes that part's label.
 */
function systemLabel(system: SystemGroup, byId: ReadonlyMap<string, SystemPart>, links: readonly SystemLink[]): string {
  if (!system.id.startsWith("linked:")) return system.label;
  const named = new Set(system.parts.filter((id) => byId.get(id)!.name === system.label));
  if (!named.size) return system.label;
  const users = new Map<string, number>();
  for (const l of links) if (named.has(l.provider)) users.set(l.provider, (users.get(l.provider) ?? 0) + 1);
  const [first] = [...named].sort((a, b) => (users.get(b) ?? 0) - (users.get(a) ?? 0) || compareText(a, b));
  return byId.get(first!)!.label;
}

function buildSystems(graph: SystemGraph, parts: readonly SystemPart[], links: readonly SystemLink[]): SystemGroup[] {
  const labels = new Map((graph.groups ?? []).map((g) => [g.id, g.label]));
  const byId = new Map(parts.map((p) => [p.id, p]));
  const systems = new Map<string, SystemGroup>();
  const systemOf = new Map<string, string>();
  for (const p of parts) {
    systemOf.set(p.id, p.system);
    const system = systems.get(p.system) ?? {
      id: p.system,
      label: labels.get(p.system) ?? p.label,
      parts: [],
      usedBy: new Set<string>(),
      uses: new Set<string>(),
    };
    system.parts.push(p.id);
    systems.set(p.system, system);
  }
  for (const link of links) {
    const user = systemOf.get(link.user)!;
    const provider = systemOf.get(link.provider)!;
    if (user === provider) continue;
    systems.get(user)!.uses.add(provider);
    systems.get(provider)!.usedBy.add(user);
  }
  for (const s of systems.values()) s.label = systemLabel(s, byId, links);
  return [...systems.values()].sort((a, b) => b.usedBy.size - a.usedBy.size || compareText(a.label, b.label));
}

export function buildSystemView(graph: SystemGraph): SystemView {
  const repos = new Set(graph.nodes.map((n) => n.repo)).size;
  const label = labeller(graph.nodes, repos);
  const parts = graph.nodes
    .map<SystemPart>((n) => ({
      id: n.id,
      name: n.name,
      label: label(n),
      kind: n.kind,
      repo: n.repo,
      path: n.service_path,
      provides: n.provides ?? {},
      system: n.group ?? n.id,
    }))
    .sort((a, b) => compareText(a.label, b.label) || compareText(a.id, b.id));
  const byId = new Map(parts.map((p) => [p.id, p]));
  const { links, imports } = buildLinks(graph, byId);
  const systems = buildSystems(graph, parts, links);
  return { parts, byId, links, imports, systems, systemById: new Map(systems.map((s) => [s.id, s])), repos };
}

/** The end a line leaves from: the caller, the publisher, or the user of a table. */
export function linkFrom(link: SystemLink): string {
  return link.role === "messages" ? link.provider : link.user;
}

export function linkTo(link: SystemLink): string {
  return link.role === "messages" ? link.user : link.provider;
}

/** Links a link folds, for "9 links". */
export function linkCount(link: SystemLink): number {
  return link.edges.reduce((n, e) => n + linkWeight(e), 0);
}

// ---------------------------------------------------------------------------
// One part's answers.
// ---------------------------------------------------------------------------

export interface AnswerRow {
  partner: string;
  link: SystemLink;
}

export interface PartAnswers {
  calledBy: AnswerRow[];
  calls: AnswerRow[];
  /** Messages and tables, either way. */
  data: AnswerRow[];
  importsFrom: string[];
  importedBy: string[];
}

export function answersFor(view: SystemView, id: string): PartAnswers {
  const out: PartAnswers = { calledBy: [], calls: [], data: [], importsFrom: [], importedBy: [] };
  for (const link of view.links) {
    if (link.user !== id && link.provider !== id) continue;
    const partner = link.user === id ? link.provider : link.user;
    const rows = link.role !== "calls" ? out.data : link.user === id ? out.calls : out.calledBy;
    rows.push({ partner, link });
  }
  for (const i of view.imports) {
    if (i.user === id) out.importsFrom.push(i.provider);
    if (i.provider === id) out.importedBy.push(i.user);
  }
  const heaviest = (a: AnswerRow, b: AnswerRow) =>
    linkCount(b.link) - linkCount(a.link) || compareText(view.byId.get(a.partner)!.label, view.byId.get(b.partner)!.label);
  for (const rows of [out.calledBy, out.calls, out.data]) rows.sort(heaviest);
  return out;
}

/** Parts with no run-time link: the ones only other packages import, and the ones nothing was read for. */
export function unlinkedParts(view: SystemView): { packagesOnly: SystemPart[]; notFound: SystemPart[] } {
  const linked = new Set(view.links.flatMap((l) => [l.user, l.provider]));
  const imported = new Set(view.imports.flatMap((i) => [i.user, i.provider]));
  const rest = view.parts.filter((p) => !linked.has(p.id));
  return { packagesOnly: rest.filter((p) => imported.has(p.id)), notFound: rest.filter((p) => !imported.has(p.id)) };
}

// ---------------------------------------------------------------------------
// A part's or a system's direct neighbours, folded by system.
// ---------------------------------------------------------------------------

export interface NeighbourRow {
  /** What a click opens: the part itself when only one of its system is involved, else the system. */
  open: { part: string } | { system: string };
  label: string;
  parts: number;
  /** The connections it folds: one per pair of parts and role. */
  links: SystemLink[];
}

export interface Neighbours {
  rows: NeighbourRow[];
  parts: number;
}

/** Who links to `ids` from outside ("usedBy"), or what they link to ("uses"), most links first. */
export function neighbours(view: SystemView, ids: ReadonlySet<string>, side: "usedBy" | "uses"): Neighbours {
  const folded = new Map<string, { parts: Set<string>; links: SystemLink[] }>();
  for (const link of view.links) {
    const [near, far] = side === "usedBy" ? [link.provider, link.user] : [link.user, link.provider];
    if (!ids.has(near) || ids.has(far)) continue;
    const key = view.byId.get(far)!.system;
    const row = folded.get(key) ?? { parts: new Set<string>(), links: [] };
    row.parts.add(far);
    row.links.push(link);
    folded.set(key, row);
  }
  const rows = [...folded].map<NeighbourRow>(([system, row]) => {
    const only = row.parts.size === 1 ? view.byId.get([...row.parts][0]!)! : null;
    return {
      open: only ? { part: only.id } : { system },
      label: only ? only.label : view.systemById.get(system)!.label,
      parts: row.parts.size,
      links: row.links,
    };
  });
  const weight = (r: NeighbourRow) => r.links.reduce((n, l) => n + linkCount(l), 0);
  rows.sort((a, b) => weight(b) - weight(a) || compareText(a.label, b.label));
  return { rows, parts: rows.reduce((n, r) => n + r.parts, 0) };
}
