/** What a link is, in words: "6 routes", "sends 1 topic". Pure, no React. */

import type { SystemEdge } from "@repowise-dev/types/workspace";
import type { SystemPageCopy } from "./page-copy";
import type { SystemLink } from "./system-view";

/** Core keeps at most this many distinct refs on an edge (`MAX_EDGE_REFS`); at the cap there may be more. */
const REFS_KEPT = 50;

/** Distinct routes, topics or tables behind an edge. An edge without its refs counts its links. */
function edgeWords(edge: SystemEdge, copy: SystemPageCopy): string {
  const refs = edge.contract_refs ? new Set(edge.contract_refs).size : edge.ref_count;
  const n = refs || Math.max(edge.weight, 1);
  return copy.count(edge, n, refs !== undefined && refs >= REFS_KEPT);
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
