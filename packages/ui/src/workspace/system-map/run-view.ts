/**
 * The page's model from a run view: what runs, the topics and stores between,
 * and the systems outside. Groups come from the system graph through each
 * unit's service. Pure, no React.
 */

import type { RunEdge, RunNode, RunView, SystemGraph } from "@repowise-dev/types/workspace";
import { withDeclared } from "./declared";
import { groupOutside, moveEdges, type OutsideHost } from "./outside";
import { assembleView, buildLinks, buildSystemView, compareText, labeller, type LinkFact, type LinkRole, type RunFacts, type SystemLink, type SystemPart, type SystemView } from "./system-view";

const ROLE: Record<RunEdge["kind"], LinkRole> = {
  calls: "calls",
  routes: "calls",
  publishes: "messages",
  delivers: "messages",
  writes: "data",
  reads: "data",
  uses: "data",
};

const DETAILS = ["product", "broker", "host", "command", "image"];

function factsOf(n: RunNode, nameOf: (service: string) => string, hosts: OutsideHost[] = []): RunFacts {
  const what = DETAILS.map((key) => n.detail[key]).find((value) => typeof value === "string");
  return {
    role: n.kind,
    noDeployFile: n.basis === "runnable_code",
    deployed: n.basis === "deploy_file",
    what: what ?? null,
    libraries: n.libraries.map((service) => ({ service, name: nameOf(service) })),
    evidence: n.evidence,
    hosts,
    unread: n.unread === true,
    unwritten: n.unwritten === true,
  };
}

function unitOf(edge: RunEdge): string {
  if (edge.whole_services) return "grpc_service";
  return edge.protocol === "topic" ? "event" : edge.protocol === "data" ? "db" : (edge.protocol ?? "other");
}

function factOf(edge: RunEdge, outside: boolean): LinkFact {
  return {
    id: edge.id,
    unit: outside && edge.kind === "calls" ? "outside_call" : unitOf(edge),
    count: edge.count,
    atLeast: false,
    weight: Math.max(edge.count, 1),
    likely: edge.level === "guess",
    ...(ROLE[edge.kind] === "calls" ? {} : { relation: edge.kind }),
    evidence: { rows: edge.evidence, total: edge.evidence_total },
  };
}

/** What kind of part it is, in the graph's words, when the server says; else its role. */
function kindOf(n: RunNode): string {
  const { part_kind } = n as RunNode & { part_kind?: string };
  return n.kind === "unplaced" ? n.kind : (part_kind ?? n.kind);
}

/** One link per pair and role. The unit is the user of the topic or store it writes to or reads from. */
function linksOf(run: Pick<RunView, "nodes" | "edges">, known: ReadonlySet<string>): SystemLink[] {
  const links = new Map<string, SystemLink>();
  const outside = new Set(run.nodes.filter((n) => n.kind === "outside").map((n) => n.id));
  for (const edge of run.edges) {
    const { source, target, kind } = edge;
    if (source === target || !known.has(source) || !known.has(target)) continue;
    const role = ROLE[kind];
    const [user, provider] = kind === "delivers" || kind === "reads" ? [target, source] : [source, target];
    const id = `${user}->${provider}:${role}`;
    const arrows = kind === "uses" ? "none" : "to";
    const link = links.get(id);
    if (!link) {
      links.set(id, { id, user, provider, role, from: source, to: target, arrows, facts: [factOf(edge, outside.has(target))] });
      continue;
    }
    link.facts.push(factOf(edge, outside.has(target)));
    // A known direction wins over an unknown one, and two known ones that differ point both ways.
    if (link.arrows === "none") Object.assign(link, { from: source, to: target, arrows });
    else if (arrows === "to" && link.from !== source) link.arrows = "both";
  }
  for (const link of links.values()) {
    // Once one entry says which way the data goes, "direction not known" beside it is wrong.
    if (link.arrows !== "none") link.facts = link.facts.filter((f) => f.relation !== "uses");
  }
  return [...links.values()].sort((a, b) => compareText(a.id, b.id));
}

/** Two repositories can each deploy a `user-db`: a part with no code of its own then says which ones name it. */
function placedNames(nodes: readonly RunNode[]): (n: RunNode) => string | null {
  const seen = new Map<string, number>();
  for (const n of nodes) seen.set(n.name, (seen.get(n.name) ?? 0) + 1);
  return (n) => (n.repo === null && seen.get(n.name)! > 1 && n.repos.length ? `${n.name} (${n.repos.join(", ")})` : null);
}

/** The run view has no imports, table names or shared history: they come from the graph, between the programs that run its services. */
function othersOf(edges: SystemGraph["edges"], { byService }: SystemView): SystemLink[] {
  const at = (service: string) => byService.get(service)![0]!.id;
  return buildLinks({ edges }, byService).others.map((l) => ({ ...l, user: at(l.user), provider: at(l.provider), from: at(l.from), to: at(l.to) }));
}

export function buildRunSystemView(stored: RunView, graph: Pick<SystemGraph, "nodes" | "groups"> & Partial<Pick<SystemGraph, "edges">>): SystemView {
  const { run, hosts } = groupOutside(stored);
  const services = new Map(graph.nodes.map((n) => [n.id, n]));
  const named = (n: RunNode) => ({ name: n.name, repo: n.repo, service_path: n.path });
  const label = labeller(run.nodes.map(named));
  const placed = placedNames(run.nodes);
  const parts = run.nodes.map<SystemPart>((n) => ({
    id: n.id,
    name: placed(n) ?? n.name,
    label: placed(n) ?? label(named(n)),
    kind: kindOf(n),
    repo: n.repo,
    path: n.path || null,
    service: n.service_id,
    run: factsOf(n, (id) => services.get(id)?.name ?? id.split("::").at(-1)!, hosts.get(n.id)),
    provides: n.provides ?? {},
    system: (n.service_id && services.get(n.service_id)?.group) || n.id,
  }));
  const links = linksOf(run, new Set(run.nodes.map((n) => n.id)));
  const view = { ...assembleView(graph, parts, links, []), notes: run.notes };
  return { ...view, others: othersOf(graph.edges ?? [], view) };
}

/** For a host that has only a run view. */
export const NO_GRAPH = { nodes: [], edges: [] } as unknown as SystemGraph;

/** The graph's services with the outside systems a run view found their code to use. */
function withOutside(view: SystemView, graph: SystemGraph, stored: RunView): SystemView {
  const { run, hosts } = groupOutside({ ...stored, nodes: stored.nodes.filter((n) => n.kind === "outside" || view.byId.has(n.service_id ?? "")) });
  const found = run.nodes.filter((n) => n.kind === "outside");
  // The other notes are about what runs, which is not what this view shows.
  const notes = stored.notes.filter((n) => n.code === "libraries_not_read");
  if (!found.length) return { ...view, notes };
  const parts = found.map<SystemPart>((n) => ({
    ...{ id: n.id, name: n.name, label: n.name, kind: kindOf(n), repo: null, path: null, service: null, provides: {}, system: n.id },
    run: factsOf(n, (id) => id, hosts.get(n.id)),
  }));
  const outside = new Set(found.map((n) => n.id));
  // The run view names the unit that calls; the graph has the service its code belongs to.
  const services = new Map(run.nodes.map((n) => [n.id, outside.has(n.id) ? n.id : n.service_id]));
  const edges = run.edges.filter((e) => outside.has(e.source) !== outside.has(e.target));
  const links = linksOf({ nodes: run.nodes, edges: moveEdges(edges, (id) => services.get(id) ?? null) }, new Set([...view.byId.keys(), ...outside]));
  return { ...assembleView(graph, [...view.parts, ...parts], [...view.links, ...links], view.others), notes };
}

/**
 * The one view the page and its header read: what runs when `run` is given,
 * else the graph's services, with the outside systems of `outsideFrom`.
 */
export function buildView(graph: SystemGraph = NO_GRAPH, run?: RunView | null, outsideFrom?: RunView | null): SystemView {
  if (run) return withDeclared(buildRunSystemView(run, graph), graph);
  const view = buildSystemView(graph);
  return withDeclared(outsideFrom ? withOutside(view, graph, outsideFrom) : view, graph);
}
