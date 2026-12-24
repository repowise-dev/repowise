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

export interface ServiceDiagnostics {
  unmatched: number;
  unmatchedByReason: Record<string, number>;
}

export function serviceDiagnostics(
  diagnostics: ExtractionDiagnostics | null | undefined,
  nodeId: string,
  resolve: ServiceResolver,
): ServiceDiagnostics {
  const out: ServiceDiagnostics = { unmatched: 0, unmatchedByReason: {} };
  if (!diagnostics) return out;
  for (const u of diagnostics.unmatched_consumers ?? []) {
    if (resolve(u.repo, u.file_path) !== nodeId) continue;
    out.unmatched += 1;
    out.unmatchedByReason[u.reason] = (out.unmatchedByReason[u.reason] ?? 0) + 1;
  }
  return out;
}
