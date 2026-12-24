/** What a link is, in words: "6 routes", "sends 1 topic". Pure, no React. */

import type { SystemEdge } from "@repowise-dev/types/workspace";
import type { SystemPageCopy } from "./page-copy";
import type { NeighbourRow, SystemLink, SystemPart } from "./system-view";

/** Core keeps the refs of an edge's first links only (`MAX_EDGE_REFS`); past that there may be more. */
const REFS_KEPT = 50;

/** Distinct routes, topics or tables behind an edge. An edge without its refs counts its links. */
function edgeWords(edge: SystemEdge, copy: SystemPageCopy): string {
  const refs = edge.contract_refs ? new Set(edge.contract_refs).size : edge.ref_count;
  const n = refs || Math.max(edge.weight, 1);
  return copy.count(edge.whole_services ? "grpc_service" : edge.kind, n, Boolean(refs) && edge.weight > REFS_KEPT);
}

/** Calls before messages and data; a type this list does not know goes last. */
const TYPE_ORDER = ["data", "topic", "socket", "grpc", "http"];

/** What a part provides: "7 routes, 3 tables". */
export function providesWords(part: SystemPart, copy: SystemPageCopy): string {
  return Object.entries(part.provides)
    .sort(([a], [b]) => TYPE_ORDER.indexOf(b) - TYPE_ORDER.indexOf(a))
    .map(([type, n]) => copy.provided(type, n))
    .join(", ");
}

/** A neighbour's caption: what the one connection carries, or how many there are. */
export function neighbourWords(row: NeighbourRow, copy: SystemPageCopy): string {
  const [only, ...more] = row.links;
  return only && !more.length ? linkWords(only, copy) : copy.neighbourCount(row.parts, row.links.length);
}

export function linkWords(link: SystemLink, copy: SystemPageCopy): string {
  return link.edges.map((e) => edgeWords(e, copy)).join(", ");
}

/** The caption of a messages or data row, seen from the part it is listed under. */
export function dataWords(link: SystemLink, part: string, copy: SystemPageCopy): string {
  const what = linkWords(link, copy);
  if (link.role === "messages") return link.provider === part ? copy.publishesTo(what) : copy.readsFrom(what);
  return link.user === part ? copy.usesTables(what) : copy.definesTables(what);
}
