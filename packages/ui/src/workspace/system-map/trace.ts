/**
 * What a change to one part reaches, or what a request from it does, step by
 * step over the links found. The server's impact is added to the steps of a
 * change, because it can follow links the map does not hold. Pure.
 */

import type { CrossRepoBlastRadius } from "@repowise-dev/types/workspace";
import type { SystemLink, SystemView } from "./system-view";
import type { Impact } from "./use-impact";

export type TraceMode = "change" | "request";

export interface Trace {
  /** Parts first reached at each step; the first step is the part itself. */
  steps: string[][];
  /** What the server names and no part here runs on its own, such as a library. */
  beside: { id: string; name: string; distance: number }[];
}

/** The ways a trace from `start` runs over a link. A shared history or table name carries nothing, and a request does not run over an import. */
function waysOver(link: SystemLink, mode: TraceMode, start: string): [string, string][] {
  const { from, to, user, provider, arrows, role, facts } = link;
  if (role === "history" || role === "tables") return [];
  if (role === "packages") return mode === "change" && facts.some((f) => !f.declared) ? [[provider, user]] : [];
  if (mode === "change") return changeWays(link, start);
  if (arrows === "both") return [[from, to], [to, from]];
  return [arrows === "none" ? [user, provider] : [from, to]];
}

/** Which end of a link feels a change to the other. */
function changeWays({ from, to, user, provider, arrows, role, facts }: SystemLink, start: string): [string, string][] {
  // With no direction known, either end may feel it.
  if (arrows !== "to") return [[from, to], [to, from]];
  // A message, or data in a store, carries a change along. A call or a table is felt by whoever uses it.
  const ofItsOwn = facts.some((f) => f.relation);
  if (role !== "messages" && !(role === "data" && ofItsOwn)) return [[provider, user]];
  // A change to the topic or the store itself is felt by whoever writes to it too.
  return ofItsOwn && provider === start && to === start ? [[from, to], [to, from]] : [[from, to]];
}

const answered = (impact: Impact): impact is CrossRepoBlastRadius => typeof impact !== "string";

function walk(start: string, ways: readonly [string, string][]): string[][] {
  const next = new Map<string, string[]>();
  for (const [a, b] of ways) next.set(a, [...(next.get(a) ?? []), b]);
  const seen = new Set([start]);
  const steps = [[start]];
  for (let last = steps[0]!; last.length; ) {
    const reached = [...new Set(last.flatMap((id) => next.get(id) ?? []))].filter((id) => !seen.has(id));
    reached.forEach((id) => seen.add(id));
    if (reached.length) steps.push(reached);
    last = reached;
  }
  return steps;
}

export function traceFrom(view: SystemView, start: string, mode: TraceMode, impact: Impact = "none"): Trace {
  const ways = [...view.links, ...view.others].flatMap((link) => waysOver(link, mode, start));
  const steps = walk(start, ways);
  const seen = new Set(steps.flat());
  const beside: Trace["beside"] = [];
  if (mode === "change" && answered(impact)) {
    const byName = view.others.filter((l) => l.role === "tables").map<[string, string]>((l) => [l.provider, l.user]);
    // The server may count a shared table name as a dependency; what only that reaches is left out.
    const doubted = new Set(byName.length ? walk(start, [...ways, ...byName]).flat() : []);
    for (const { id, name, distance } of [...impact.impacted].sort((a, b) => a.distance - b.distance)) {
      const parts = view.byId.has(id) ? [id] : (view.byService.get(id) ?? []).map((p) => p.id);
      if (!parts.length) beside.push({ id, name, distance });
      const fresh = parts.filter((p) => !seen.has(p) && !doubted.has(p));
      if (!fresh.length) continue;
      fresh.forEach((p) => seen.add(p));
      const at = Math.min(Math.max(distance, 1), steps.length);
      steps[at] = [...(steps[at] ?? []), ...fresh];
    }
  }
  return { steps, beside };
}

/** The step each part is reached at, up to `at`. */
export function stepsUpTo(trace: Trace, at: number): Map<string, number> {
  return new Map(trace.steps.slice(0, at + 1).flatMap((ids, step) => ids.map((id) => [id, step] as const)));
}

/** Whether the trace has gone over a line: from a part to one it first reached at the next step. `reached` begins with the start. */
export function wentOver(links: readonly SystemLink[], mode: TraceMode, reached: ReadonlyMap<string, number>): boolean {
  const [start = ""] = reached.keys();
  return links.some((link) => waysOver(link, mode, start).some(([a, b]) => reached.has(a) && reached.get(b) === reached.get(a)! + 1));
}
