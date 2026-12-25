/** What could not be read in each repository, from the stored diagnostics and the run view's notes. Pure. */

import type { ExtractionDiagnostics } from "@repowise-dev/types/workspace";
import type { SystemPageCopy } from "./page-copy";
import type { RunViewNote } from "./system-view";

export type UnreadWhat = "messages" | "calls" | "addresses" | "topics" | "routes";

export interface Unread {
  what: UnreadWhat;
  count: number;
}

/** By repository: the server counts by repository, not by service. */
export function unreadByRepo(diagnostics: ExtractionDiagnostics | null | undefined): ReadonlyMap<string, Unread[]> {
  const out = new Map<string, Unread[]>();
  const add = (what: UnreadWhat, counts: Iterable<readonly [string, number | null | undefined]>) => {
    for (const [repo, count] of counts) if (count) out.set(repo, [...(out.get(repo) ?? []), { what, count }]);
  };
  if (!diagnostics) return out;
  const repos = diagnostics.repo_breakdown ?? [];
  add("messages", Object.entries(diagnostics.unrecognised_message_files ?? {}));
  add("topics", repos.map((r) => [r.repo, r.topic_names_unresolved] as const));
  add("calls", Object.entries(diagnostics.unrecognised_call_files ?? {}));
  add("addresses", repos.map((r) => [r.repo, r.http_consumers_unresolved] as const));
  add("routes", Object.entries(diagnostics.http_routes_unresolved ?? {}));
  return out;
}

/** What was not read in a repository, one sentence each. */
export function unreadWords(repo: string, unread: ReadonlyMap<string, readonly Unread[]>, notes: readonly RunViewNote[], copy: SystemPageCopy): string[] {
  return [
    ...(unread.get(repo) ?? []).map(({ what, count }) => copy.unread(what, count)),
    ...notes.flatMap((n) => (n.repo === repo && n.code === "libraries_not_read" ? (copy.note(n.code, repo) ?? n.text) : [])),
  ];
}
