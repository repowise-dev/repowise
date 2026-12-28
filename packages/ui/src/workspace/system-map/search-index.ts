/**
 * Map search as data: parts and systems matched over the page's view with
 * Fuse (the Architecture graph's search, `use-graph-search.ts`), routes from
 * contract links the host loads, resolved to the services that serve and call
 * them. Pure, no React.
 */

import Fuse from "fuse.js";
import type { SystemGraph, WorkspaceContractLinkEntry } from "@repowise-dev/types";
import { routeName } from "./link-evidence";
import { serviceResolver, type ServiceResolver } from "./system-map-model";
import type { SystemView } from "./system-view";

/** The link fields a route hit reads; the contracts endpoint's link rows fit. */
export type SystemMapRouteLink = Pick<
  WorkspaceContractLinkEntry,
  "contract_id" | "contract_type" | "provider_repo" | "provider_file" | "consumer_repo" | "consumer_file"
>;

/** Loads the contract links matching a query (every term must match), e.g. `/api/workspace/contracts?q=`. */
export type SystemMapRouteLoader = (query: string) => Promise<readonly SystemMapRouteLink[]>;

export type SearchHit =
  | { kind: "service"; id: string; label: string; detail: string }
  | { kind: "group"; id: string; label: string; parts: number }
  | {
      kind: "route";
      id: string;
      label: string;
      contractType: string;
      provider: string;
      /** The service that calls the route most; null when only the provider's own service does. */
      consumer: string | null;
      /** Other calling services beyond `consumer`. */
      otherConsumers: number;
      /** The file the query matched when it is not in the route's own name. */
      matchedFile: string | null;
    };

interface Entry {
  id: string;
  label: string;
  detail: string;
}

type GroupEntry = Omit<Entry, "detail"> & { parts: number };

export interface MapSearchIndex {
  services: Fuse<Entry>;
  groups: Fuse<GroupEntry>;
  /** Owner of a file, kept only when it is a service on the map. */
  resolve: (repo: string, file: string) => string | null;
}

/** Search results per section, at most this many each. */
export const SEARCH_LIMIT = 6;
/** Below this many characters nothing is searched; one letter matches most of an estate. */
export const SEARCH_MIN_CHARS = 2;

const byLabel = (a: Omit<Entry, "detail">, b: Omit<Entry, "detail">) => (a.label < b.label ? -1 : a.label > b.label ? 1 : a.id < b.id ? -1 : 1);

/**
 * One index per view. Entries are fed in label order, so equal scores keep
 * a stable, alphabetical order. The name weighs most; the id and repo let
 * `ordering.api::src` or a repo alias find a service too.
 */
export function buildSearchIndex(graph: Pick<SystemGraph, "nodes">, view: SystemView): MapSearchIndex {
  const services = view.parts
    .map((p) => ({ id: p.id, label: p.name, detail: [p.repo, p.path].filter(Boolean).join("/") }))
    .sort(byLabel);
  const groups = view.systems
    .filter((s) => s.parts.length > 1)
    .map((s) => ({ id: s.id, label: s.label, parts: s.parts.length }))
    .sort(byLabel);
  const options = {
    keys: [
      { name: "label", weight: 2 },
      { name: "id", weight: 1 },
      { name: "detail", weight: 1 },
    ],
    threshold: 0.4,
    ignoreLocation: true,
  };
  return {
    services: new Fuse(services, options),
    groups: new Fuse(groups, { ...options, keys: options.keys.slice(0, 2) }),
    resolve: onMap(serviceResolver({ nodes: [...graph.nodes, ...servicesOf(view)] }), view),
  };
}

/** The services a run view names, by repository and path: it can be drawn without the system graph. */
function servicesOf(view: SystemView) {
  const ids = view.parts.flatMap((p) => [p.service, ...(p.run?.libraries.map((l) => l.service) ?? [])]);
  return ids.flatMap((id) => {
    const [repo, service_path] = id?.split("::") ?? [];
    return repo && service_path ? [{ repo, service_path }] : [];
  });
}

/** The part whose code a file is: the one that runs its service, or the only one that ships it as a library. */
function onMap(resolve: ServiceResolver, view: SystemView) {
  return (repo: string, file: string) => {
    const service = resolve(repo, file);
    const own = view.byService.get(service)?.[0];
    if (own) return own.id;
    const [only, ...more] = view.parts.filter((p) => p.run?.libraries.some((l) => l.service === service));
    return only && !more.length ? only.id : null;
  };
}

const words = (query: string) => query.toLowerCase().split(/\s+/).filter(Boolean);
const holds = (text: string, terms: readonly string[]) => terms.every((t) => text.toLowerCase().includes(t));

/** Services, then groups, best match first in each. A near spelling counts only when nothing holds the words as typed. */
export function searchMap(index: MapSearchIndex, query: string, limit = SEARCH_LIMIT): SearchHit[] {
  const q = query.trim();
  if (q.length < SEARCH_MIN_CHARS) return [];
  const services = index.services.search(q).map(({ item }) => ({ kind: "service" as const, ...item }));
  const groups = index.groups.search(q).map(({ item }) => ({ kind: "group" as const, ...item }));
  const terms = words(q);
  const asTyped = (hit: { id: string; label: string; detail?: string }) => holds(`${hit.label} ${hit.id} ${hit.detail ?? ""}`, terms);
  const exact = services.some(asTyped) || groups.some(asTyped);
  const kept = <T extends { id: string; label: string }>(hits: T[]) => (exact ? hits.filter(asTyped) : hits).slice(0, limit);
  return [...kept(services), ...kept(groups)];
}

/**
 * Route hits from contract links: one per (route, providing service), routes
 * whose name holds the query first, then most calling links. The loader also
 * matches files, so a hit by its file says which one. The top caller is the service with the most links to
 * it, ties by id; a caller inside the provider's own service is not one, and
 * a side that resolves to no service on the map is dropped.
 */
export function routeHits(
  links: readonly SystemMapRouteLink[],
  resolve: MapSearchIndex["resolve"],
  query = "",
  limit = SEARCH_LIMIT,
): SearchHit[] {
  const terms = words(query);
  const routes = new Map<string, { link: SystemMapRouteLink; provider: string; named: boolean; file: string | null; callers: Map<string, number>; links: number }>();
  for (const link of links) {
    const provider = resolve(link.provider_repo, link.provider_file);
    if (!provider) continue;
    const key = `${link.contract_id}\u0000${provider}`;
    const row = routes.get(key) ?? { link, provider, named: holds(link.contract_id, terms), file: null, callers: new Map<string, number>(), links: 0 };
    routes.set(key, row);
    row.links += 1;
    if (!row.named) row.file ??= [link.consumer_file, link.provider_file].find((f) => terms.some((t) => holds(f, [t]))) ?? null;
    const consumer = resolve(link.consumer_repo, link.consumer_file);
    if (consumer && consumer !== provider) row.callers.set(consumer, (row.callers.get(consumer) ?? 0) + 1);
  }
  return [...routes.entries()]
    .sort(([ka, a], [kb, b]) => Number(b.named) - Number(a.named) || b.links - a.links || (ka < kb ? -1 : 1))
    .slice(0, limit)
    .map(([key, r]) => {
      const callers = [...r.callers.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
      return {
        kind: "route" as const,
        id: key,
        label: routeName(r.link.contract_id),
        contractType: r.link.contract_type,
        provider: r.provider,
        consumer: callers[0]?.[0] ?? null,
        otherConsumers: Math.max(callers.length - 1, 0),
        matchedFile: r.file,
      };
    });
}
