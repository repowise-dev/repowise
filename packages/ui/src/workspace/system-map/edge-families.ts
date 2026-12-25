/**
 * Edge families: Runtime, Data, Build and History. Which kind belongs to which
 * family lives on the kind registry (`SYSTEM_EDGE_KINDS[kind].family`). Pure, no React.
 */

import { edgeKindStyle, type EdgeFamily } from "./edge-kinds";

const FAMILIES: ReadonlySet<string> = new Set<EdgeFamily>(["runtime", "data", "build", "history"]);

/**
 * An edge's family: the `family` the server sent when it is one we know, else
 * the kind registry's (payloads written before the field existed). An unknown
 * kind is History, as in core.
 */
export function edgeFamilyOf(edge: { kind: string; family?: string | null | undefined }): EdgeFamily {
  const sent = edge.family;
  return sent && FAMILIES.has(sent) ? (sent as EdgeFamily) : edgeKindStyle(edge.kind).family;
}

/** Links an edge stands for. An edge exists, so it is never fewer than one. */
export function linkWeight(edge: { weight: number }): number {
  return edge.weight > 1 ? edge.weight : 1;
}
