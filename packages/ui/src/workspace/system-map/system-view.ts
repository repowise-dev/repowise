/**
 * The system page's model: parts, the links between them at run time, and the
 * systems they form. Built here from the stored system graph, and from the run
 * view in `run-view.ts`; everything the page draws, lists or counts reads this
 * one shape. Pure, no React.
 *
 * A link keeps its dependency ends (`user` depends on `provider`), because
 * "used by" follows them, beside the ends of the line drawn, which follow the
 * call or the data: a message runs from its publisher to its reader.
 */

import type { RunEdge, RunEvidence, RunNode, RunView, SystemEdge, SystemGraph } from "@repowise-dev/types/workspace";
import type { Declarations } from "./declared";
import { edgeFamilyOf, linkWeight } from "./edge-families";
import { nodeKind } from "./node-kinds";
import type { OutsideHost } from "./outside";
import type { SystemPageCopy } from "./page-copy";

export interface SystemPart {
  id: string;
  /** The name on a box; module names such as `api` can repeat. */
  name: string;
  /** The name in running text and lists: "repo / name" where the bare name would not say which. */
  label: string;
  /** A key of the node-kind registry; a newer server may send one it does not hold. */
  kind: string;
  /** Null for what no repository holds: a topic, a store, an outside system. */
  repo: string | null;
  path: string | null;
  /** The system-graph service its code belongs to, for impact and diagnostics. */
  service: string | null;
  /** What the run view adds: why it is listed and where that was read. */
  run?: RunFacts;
  /** What it provides, by contract type; empty when it is not known. */
  provides: Record<string, number>;
  /** Id of the system it belongs to; its own id when it is in no group. */
  system: string;
}

export interface RunFacts {
  /** Its role when running. The part's `kind` can say more: a `store` that is a cache. */
  role: RunNode["kind"];
  /** It can run, and no deploy file starts it. */
  noDeployFile: boolean;
  /** A deploy file names it. */
  deployed: boolean;
  /** The product, image or command that tells what it is. */
  what: string | null;
  /** The libraries it ships, as system-graph services. */
  libraries: { service: string; name: string }[];
  evidence: RunEvidence[];
  /** The hosts an outside company stands for, when there are several. */
  hosts: OutsideHost[];
  /** A topic no reader, or no sender, was found for. */
  unread: boolean;
  unwritten: boolean;
}

/** What a link is. The first three happen at run time. The rest are imports, two parts that name one table, and files that change together. */
export type LinkRole = "calls" | "messages" | "data" | "packages" | "tables" | "history";

export const RUN_ROLES: readonly LinkRole[] = ["calls", "messages", "data"];
export const LINK_ROLES: readonly LinkRole[] = [...RUN_ROLES, "packages", "tables", "history"];

export interface SystemLink {
  id: string;
  user: string;
  provider: string;
  role: LinkRole;
  /** The ends of its line. */
  from: string;
  to: string;
  /** `none` when which way the data goes is not known. */
  arrows: "to" | "both" | "none";
  /** What was found, one entry per kind. */
  facts: LinkFact[];
}

export interface LinkFact {
  id: string;
  /** What is counted: `http`, `grpc`, `grpc_service`, `event`, `db`... */
  unit: string;
  /** Distinct routes, topics or tables; 0 when only configuration names the other end. */
  count: number;
  /** The stored list was cut, so there may be more. */
  atLeast: boolean;
  /** Links it stands for, for "9 links" when the list was cut. */
  weight: number;
  likely: boolean;
  /** A manifest names it, and no use was seen. */
  declared?: true;
  /** How a run-view edge joins a unit to a topic or a store. */
  relation?: RunEdge["kind"];
  /** The stored edge whose rows the host loads, or the rows themselves. */
  evidence: { source: string; target: string; kind: string } | { rows: RunEvidence[]; total: number };
}

export type RunViewNote = RunView["notes"][number];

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
  /** The parts that run a system-graph service, for ids that come from the graph; one that answers calls before a job or worker. */
  byService: ReadonlyMap<string, readonly SystemPart[]>;
  /** The run-time links. */
  links: SystemLink[];
  /** What joins parts without running between them: drawn only when asked for. */
  others: SystemLink[];
  systems: SystemGroup[];
  systemById: ReadonlyMap<string, SystemGroup>;
  /** What the reader could not find, by reason and repository. */
  notes: RunViewNote[];
  /** What manifests say about each part; no entry when the server did not say. */
  declared: ReadonlyMap<string, Declarations>;
}

/** Core keeps the refs of an edge's first links only (`MAX_EDGE_REFS`); past that there may be more. */
const REFS_KEPT = 50;

/** Distinct routes, topics or tables behind an edge. An edge without its refs counts its links. */
function factOf(edge: SystemEdge): LinkFact {
  const refs = edge.contract_refs ? new Set(edge.contract_refs).size : edge.ref_count;
  return {
    id: edge.id,
    unit: edge.whole_services ? "grpc_service" : edge.strategy === "shared_table" ? "same_table" : edge.kind,
    count: refs || linkWeight(edge),
    atLeast: Boolean(refs) && edge.weight > REFS_KEPT,
    weight: linkWeight(edge),
    // A query is linked to every repository that declares a table of that name, so which one it means is not certain.
    likely: edge.match_type === "candidate" || roleOf(edge) === "data",
    evidence: { source: edge.source, target: edge.target, kind: edge.kind },
  };
}

function roleOf(edge: SystemEdge): LinkRole {
  const family = edgeFamilyOf(edge);
  // Two parts that both declare a table share a name, which is not data going from one to the other.
  if (family === "data") return edge.strategy === "shared_table" ? "tables" : "data";
  if (family === "build") return "packages";
  if (family === "history") return "history";
  return edge.kind === "event" ? "messages" : "calls";
}

interface Named {
  name: string;
  repo: string | null;
  service_path: string | null;
}

/** The folder to show beside a name that does not say where the part is: "api-service" in `apps/api`. */
export function folderBeside({ name, path }: Pick<SystemPart, "name" | "path">): string | null {
  return path && path.split("/").pop()!.toLowerCase() !== name.toLowerCase() ? path : null;
}

/** The name in running text: with the repository when another part has the same name, and the whole path when that is still taken. */
export function labeller(nodes: readonly Named[]): (n: Named) => string {
  const repos = countRepos(nodes);
  const named = new Map<string, number>();
  for (const n of nodes) named.set(n.name, (named.get(n.name) ?? 0) + 1);
  const short = (n: Named) => {
    return !n.repo || n.name === n.repo || repos === 1 || named.get(n.name) === 1 ? n.name : `${n.repo} / ${n.name}`;
  };
  const seen = new Map<string, number>();
  for (const n of nodes) seen.set(short(n), (seen.get(short(n)) ?? 0) + 1);
  return (n) => {
    const label = short(n);
    if (seen.get(label) === 1 || !n.service_path) return label;
    return repos > 1 ? `${n.repo} / ${n.service_path}` : n.service_path;
  };
}

export const compareText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** The graph's links, and what else joins its parts. */
export function buildLinks(graph: Pick<SystemGraph, "edges">, known: { has(id: string): boolean }): { links: SystemLink[]; others: SystemLink[] } {
  const links = new Map<string, SystemLink>();
  for (const edge of graph.edges) {
    const { source: user, target: provider } = edge;
    if (user === provider || !known.has(user) || !known.has(provider)) continue;
    const role = roleOf(edge);
    const id = `${user}->${provider}:${role}`;
    // A message leaves its publisher, which its reader depends on.
    const [from, to] = role === "messages" ? [provider, user] : [user, provider];
    const link = links.get(id) ?? { id, user, provider, role, from, to, arrows: role === "history" || role === "tables" ? "none" : "to", facts: [] };
    link.facts.push(factOf(edge));
    links.set(id, link);
  }
  const all = [...links.values()].sort((a, b) => compareText(a.id, b.id));
  return { links: all.filter((l) => RUN_ROLES.includes(l.role)), others: all.filter((l) => !RUN_ROLES.includes(l.role)) };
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

function buildSystems(graph: Pick<SystemGraph, "groups">, parts: readonly SystemPart[], links: readonly SystemLink[]): SystemGroup[] {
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

/** The view of parts and links that are already built: the lookups and the systems they form. */
export function assembleView(graph: Pick<SystemGraph, "groups">, unsorted: SystemPart[], links: SystemLink[], others: SystemLink[]): SystemView {
  const parts = unsorted.sort((a, b) => compareText(a.label, b.label) || compareText(a.id, b.id));
  const systems = buildSystems(graph, parts, links);
  const byService = new Map<string, SystemPart[]>();
  const background = (p: SystemPart) => Number(p.kind === "job" || p.kind === "worker" || p.run?.role === "job" || p.run?.role === "worker");
  for (const p of [...parts].sort((a, b) => background(a) - background(b))) {
    if (p.service) byService.set(p.service, [...(byService.get(p.service) ?? []), p]);
  }
  return { parts, byId: new Map(parts.map((p) => [p.id, p])), byService, links, others, systems, systemById: new Map(systems.map((s) => [s.id, s])), notes: [], declared: new Map() };
}

export function buildSystemView(graph: SystemGraph): SystemView {
  const label = labeller(graph.nodes);
  const parts = graph.nodes.map<SystemPart>((n) => ({
    id: n.id,
    name: n.name,
    label: label(n),
    kind: n.kind,
    repo: n.repo,
    path: n.service_path,
    service: n.id,
    provides: n.provides ?? {},
    system: n.group ?? n.id,
  }));
  const { links, others } = buildLinks(graph, new Set(graph.nodes.map((n) => n.id)));
  return assembleView(graph, parts, links, others);
}

/** A system no repository here holds. */
export function isOutside(part: SystemPart): boolean {
  return nodeKind(part.kind).place === "outside";
}

/** The run-time links between the parts themselves. */
export function linksInside(view: SystemView): SystemLink[] {
  return view.links.filter((l) => !isOutside(view.byId.get(l.user)!) && !isOutside(view.byId.get(l.provider)!));
}

/** What services use and no repository holds as code: a topic, a store, an outside system. */
export function isShared(part: SystemPart): boolean {
  const { place } = nodeKind(part.kind);
  return place === "data" || place === "outside";
}

/** The repositories a set of nodes comes from. */
export function countRepos(nodes: readonly { repo: string | null }[]): number {
  return new Set(nodes.flatMap((n) => n.repo ?? [])).size;
}

/** How much a fact carries, as its caption says it: distinct routes or tables, else its links when that list was cut. */
function factCount(fact: LinkFact): number {
  return fact.atLeast ? fact.weight : Math.max(fact.count, 1);
}

/** The number on a link's line: what its captions add up to. Two calls of one route are one route. */
export function linkCount(link: SystemLink): number {
  return link.facts.reduce((n, f) => n + factCount(f), 0);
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
  /** What it uses outside, whatever the link. */
  outside: AnswerRow[];
  /** Imports, table names and shared history, either way. */
  others: AnswerRow[];
}

/** The questions that make sense for a kind of part: nothing calls a topic, and what an outside system calls is not read. */
export function questionsFor(kind: SystemPart["kind"]): { calledBy: boolean; calls: boolean; data: boolean } {
  const { place } = nodeKind(kind);
  const named = place === "data" || kind === "unplaced";
  return { calledBy: !named, calls: !named && place !== "outside", data: place !== "outside" && kind !== "unplaced" };
}

export function answersFor(view: SystemView, id: string): PartAnswers {
  const out: PartAnswers = { calledBy: [], calls: [], data: [], outside: [], others: [] };
  for (const link of [...view.links, ...view.others]) {
    // What a manifest declares has its own lists.
    if ((link.user !== id && link.provider !== id) || link.facts.every((f) => f.declared)) continue;
    const partner = link.user === id ? link.provider : link.user;
    if (!RUN_ROLES.includes(link.role)) out.others.push({ partner, link });
    else if (link.user === id && isOutside(view.byId.get(partner)!)) out.outside.push({ partner, link });
    else if (link.role !== "calls") out.data.push({ partner, link });
    else (link.user === id ? out.calls : out.calledBy).push({ partner, link });
  }
  const heaviest = (a: AnswerRow, b: AnswerRow) =>
    linkCount(b.link) - linkCount(a.link) || compareText(view.byId.get(a.partner)!.label, view.byId.get(b.partner)!.label);
  for (const rows of [out.calledBy, out.calls, out.data, out.outside, out.others]) rows.sort(heaviest);
  return out;
}

/** Only names several units can write are left: a view that holds none of the units using them. */
export function namesOnly(view: SystemView): boolean {
  return view.parts.length > 0 && view.parts.every((p) => p.run?.role === "topic" || isOutside(p));
}

/** Parts with no run-time link: the ones packages link, the ones only shared history or a table name does, and the ones nothing was found for. */
export function unlinkedParts(view: SystemView): { packagesOnly: SystemPart[]; namesOrHistory: SystemPart[]; notFound: SystemPart[] } {
  const ends = (links: readonly SystemLink[]) => new Set(links.flatMap((l) => [l.user, l.provider]));
  const linked = ends(view.links);
  const imported = ends(view.others.filter((l) => l.role === "packages"));
  const together = ends(view.others.filter((l) => l.role !== "packages"));
  const rest = view.parts.filter((p) => !linked.has(p.id) && p.kind !== "unplaced" && !isOutside(p));
  return {
    packagesOnly: rest.filter((p) => imported.has(p.id)),
    namesOrHistory: rest.filter((p) => !imported.has(p.id) && together.has(p.id)),
    notFound: rest.filter((p) => !imported.has(p.id) && !together.has(p.id)),
  };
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

/** Names a sentence lists before "and N more". */
const SENTENCE_NAMES = 5;

/** "a, b, c and 4 more". */
export function nameList(ids: readonly string[], view: SystemView, copy: Pick<SystemPageCopy, "moreNames">, limit = SENTENCE_NAMES): string {
  const names = ids.slice(0, limit).map((id) => view.byId.get(id)?.label ?? id);
  const rest = ids.length - names.length;
  return rest > 0 ? `${names.join(", ")} ${copy.moreNames(rest)}` : names.join(", ");
}
