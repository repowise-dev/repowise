/**
 * The evidence behind a link between two services: the host's loader for it,
 * a row's one-line name, and its key. Read by every view that lists routes,
 * so it knows nothing about how the services are drawn. Pure, no React.
 */

import type { ServiceLinkEntry, ServiceLinksBetween } from "@repowise-dev/types/workspace";
import { parseContractId } from "../contract-facts";
import { edgeKindStyle } from "./edge-kinds";

/** A contract a host can route to. */
export interface ContractRef {
  contract_id: string;
  repo: string;
  file_path?: string | undefined;
}

/** Options a host's loader takes; mirrors `GET /api/workspace/system-graph/links`. */
export interface LinksBetweenOptions {
  kind?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

/** The host's loader: one page of rows between `a` and `b`. */
export type LoadLinksBetween = (a: string, b: string, opts: LinksBetweenOptions) => Promise<ServiceLinksBetween>;

/** "GET /carts/{id}": the contract as a reader names it, not its stored id. */
export function routeName(contractId: string): string {
  const { method, label } = parseContractId(contractId);
  return method ? `${method === "*" ? "ANY" : method} ${label}` : label;
}

/** A row's one-line name: the route, the package, or the file pair. */
export function routeTitle(row: ServiceLinkEntry): string {
  if (row.link) return routeName(row.link.contract_id);
  if (row.package_dep) {
    const d = row.package_dep;
    return d.requested_version ? `${d.target_package} ${d.requested_version}` : d.target_package;
  }
  if (row.co_change) return `${row.co_change.source_file} with ${row.co_change.target_file}`;
  return edgeKindStyle(row.kind).label;
}

/** A stable key for a row: its evidence and both ends. */
export function routeKey(row: ServiceLinkEntry): string {
  const l = row.link;
  if (l) return `c|${row.direction}|${l.contract_id}|${l.provider_repo}/${l.provider_file}|${l.consumer_repo}/${l.consumer_file}`;
  const d = row.package_dep;
  if (d) return `p|${row.direction}|${d.source_repo}/${d.source_manifest}|${d.target_package}`;
  const c = row.co_change;
  if (c) return `h|${c.source_repo}/${c.source_file}|${c.target_repo}/${c.target_file}`;
  return `${row.kind}|${row.direction}`;
}

/** True when a response carries the graph-older-than-contracts flag. */
export function isStale(page: Pick<ServiceLinksBetween, "stale_graph"> | null | undefined): boolean {
  return page?.stale_graph === true;
}
