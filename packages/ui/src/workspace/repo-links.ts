/** Links between a workspace's repositories, as the pages word and draw them. */

export interface RepoLink {
  /** The repository that depends on `target`. */
  source: string;
  target: string;
  /** A system graph edge kind. */
  kind: string;
  count: number;
  /** For `db`: the two only name a table alike, which is no link. */
  same_name?: boolean;
}

export type LinkWay = "calls" | "events" | "uses" | "data";

const WAYS: Record<string, LinkWay> = {
  http: "calls",
  grpc: "calls",
  socket: "calls",
  event: "events",
  package: "uses",
  db: "data",
};

/** What a link kind says, or null for a kind that is no dependency. */
export function linkWay(kind: string): LinkWay | null {
  return WAYS[kind] ?? null;
}

/**
 * The links that say one of these repositories depends on another. A table
 * link counts only when a query was matched to the other's table.
 */
export function dependencyLinks(links: readonly RepoLink[], repos: readonly string[]): RepoLink[] {
  const known = new Set(repos);
  return links.filter(
    (l) => linkWay(l.kind) && (l.kind !== "db" || l.same_name === false) && l.source !== l.target && known.has(l.source) && known.has(l.target),
  );
}

/** One repository's links to the others, by what they say and which way they run. */
export interface RepoConnection {
  way: LinkWay;
  /** `both` when each side depends on the other in the same way. */
  direction: "out" | "in" | "both";
  repos: string[];
}

/** `links` must come from `dependencyLinks`. */
export function connectionsOf(repo: string, links: readonly RepoLink[]): RepoConnection[] {
  const out: RepoConnection[] = [];
  for (const way of ["calls", "events", "uses", "data"] as const) {
    const of = links.filter((l) => linkWay(l.kind) === way);
    const to = new Set(of.filter((l) => l.source === repo).map((l) => l.target));
    const from = new Set(of.filter((l) => l.target === repo).map((l) => l.source));
    const add = (direction: RepoConnection["direction"], repos: string[]) => {
      if (repos.length) out.push({ way, direction, repos: repos.sort() });
    };
    add("both", [...to].filter((r) => from.has(r)));
    add("in", [...from].filter((r) => !to.has(r)));
    add("out", [...to].filter((r) => !from.has(r)));
  }
  return out;
}

/** Repositories others depend on, by how many do. A database two may share points neither way. `links` must come from `dependencyLinks`. */
export function mostDependedOn(links: readonly RepoLink[]): { repo: string; by: number }[] {
  const users = new Map<string, Set<string>>();
  for (const l of links) {
    if (linkWay(l.kind) !== "data") users.set(l.target, (users.get(l.target) ?? new Set()).add(l.source));
  }
  return [...users]
    .map(([repo, by]) => ({ repo, by: by.size }))
    .sort((a, b) => b.by - a.by || a.repo.localeCompare(b.repo));
}
