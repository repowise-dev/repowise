/**
 * Joins the page and its search read from: the system graph names services,
 * while links and diagnostics name files. Pure, no React.
 */

import type { ExtractionDiagnostics, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";

/**
 * Resolves `(repo, file)` to the service that owns it. A file belongs to the
 * deepest declared service path containing it, else to the repo-root node.
 */
export type ServiceResolver = (repo: string, file: string) => string;

export function serviceResolver(graph: { nodes: readonly Pick<SystemNode, "repo" | "service_path">[] }): ServiceResolver {
  const paths = new Map<string, string[]>();
  for (const n of graph.nodes) {
    if (!n.service_path) continue;
    const list = paths.get(n.repo) ?? [];
    list.push(n.service_path);
    paths.set(n.repo, list);
  }
  // Longest first, so a nested service wins over its parent.
  for (const list of paths.values()) list.sort((a, b) => b.length - a.length);
  return (repo, file) => {
    for (const p of paths.get(repo) ?? []) {
      if (file === p || file.startsWith(`${p}/`)) return `${repo}::${p}`;
    }
    return repo;
  };
}

const CALLS = new Set(["http", "grpc", "socket"]);

/** Calls and table reads of one service with no provider here, and its calls to outside hosts, which were never meant to have one. */
export interface UnmatchedOfService {
  calls: number;
  tableReads: number;
  outsideHosts: number;
}

/** One is a contract id in one file, however often the file repeats it, as in the count of the whole workspace. */
export function unmatchedOf(diagnostics: ExtractionDiagnostics | null | undefined, service: string, resolve: ServiceResolver): UnmatchedOfService {
  const out: UnmatchedOfService = { calls: 0, tableReads: 0, outsideHosts: 0 };
  const seen = new Set<string>();
  for (const u of diagnostics?.unmatched_consumers ?? []) {
    const key = [u.repo, u.file_path, u.contract_id, u.reason].join("\u0000");
    if (u.reason === "internal_only" || seen.has(key) || resolve(u.repo, u.file_path) !== service) continue;
    seen.add(key);
    if (u.reason === "external_host") out.outsideHosts += 1;
    else if (u.contract_type === "data") out.tableReads += 1;
    else if (CALLS.has(u.contract_type)) out.calls += 1;
  }
  return out;
}
