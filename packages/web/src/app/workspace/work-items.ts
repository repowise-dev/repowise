import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import type { SharedWorkItem } from "@repowise-dev/ui/workspace/shared-work";
import { formatDate, parseDate } from "@repowise-dev/ui/lib/format";
import { changeHref, shortChangeId } from "@/lib/changes";

type Work = NonNullable<WorkspaceBriefingResponse["changed"]>[number];

/** Repositories the Overview lists before the rest go behind "Show all" and the search. */
export const OVERVIEW_ROWS = 10;

/** Each member's repository id by alias; a member with no index has none. */
export type RepoIds = Readonly<Record<string, string>>;

export function repoHref(ids: RepoIds, alias: string): string | null {
  return ids[alias] ? `/repos/${ids[alias]}/overview` : null;
}

/** A piece of work with its changes under the repository each belongs to, all linked to their pages. */
export function toWorkItem(work: Work, ids: RepoIds): SharedWorkItem {
  const byRepo = new Map<string, Work["changes"]>();
  for (const c of work.changes) byRepo.set(c.repo, [...(byRepo.get(c.repo) ?? []), c]);
  return {
    title: work.title,
    detail: work.detail,
    repos: [...byRepo].map(([alias, changes]) => ({
      name: alias,
      href: repoHref(ids, alias),
      changes: changes.map((c) => ({
        id: c.id,
        label: c.ref ?? shortChangeId(c.id).replace(/^commit-/, ""),
        title: c.title,
        href: ids[alias] ? changeHref(ids[alias], c.id) : null,
      })),
    })),
  };
}

/** The day a window ended, when that is over two days ago; null for one that ends about now. */
export function pastEnd(until: string | null | undefined): string | null {
  return until && Date.now() - parseDate(until).getTime() > 2 * 86_400_000 ? formatDate(until) : null;
}

/** How many changes a briefing holds, and how many of them have no written summary. */
export function changeTotals({ repos }: WorkspaceBriefingResponse): { changes: number; missing: number } {
  const changes = repos.reduce((n, r) => n + r.changes, 0);
  return { changes, missing: changes - repos.reduce((n, r) => n + r.summaries, 0) };
}

/** Why a briefing has no written work, as a message of `views.workspace.since`. */
export function proseNote({ prose_status }: WorkspaceBriefingResponse, stalled: boolean) {
  if (stalled) return "stalled";
  if (prose_status === "writing") return "writing";
  if (prose_status === "failed") return "proseFailed";
  return prose_status === "off" ? "proseOff" : null;
}

/** The first sentence, past an "e.g.", for a row; the repository's own page has the rest. */
export function firstSentence(text: string): string {
  return /^[\s\S]+?(?<!\b[a-z]\.[a-z])[.!?。！？](?=\s|$|[^\x00-\x7f])/i.exec(text.trim())?.[0] ?? text.trim();
}

/** `text` cut where each repository is first named, so the name can link to it. */
export function splitNames(text: string, names: readonly string[]): { text: string; repo?: string }[] {
  const left = new Set(names);
  const parts: { text: string; repo?: string }[] = [];
  let rest = text.replace(/`|\*\*/g, "");
  while (left.size) {
    let hit: { at: number; name: string } | null = null;
    for (const name of left) {
      const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const at = rest.search(new RegExp(`(?<![\\w./-])${escaped}(?![\\w/-]|\\.\\w)`));
      if (at >= 0 && (!hit || at < hit.at || (at === hit.at && name.length > hit.name.length))) hit = { at, name };
    }
    if (!hit) break;
    if (hit.at > 0) parts.push({ text: rest.slice(0, hit.at) });
    parts.push({ text: hit.name, repo: hit.name });
    rest = rest.slice(hit.at + hit.name.length);
    left.delete(hit.name);
  }
  if (rest) parts.push({ text: rest });
  return parts;
}
