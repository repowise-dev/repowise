export const REPO_ORDER_COOKIE = "NEXT_REPO_ORDER";

export type RepoOrder = "default" | "alphabetical";

export function parseRepoOrder(value: string | undefined): RepoOrder {
  return value === "alphabetical" ? value : "default";
}

export function repoOrderCookie(order: RepoOrder): string {
  return `${REPO_ORDER_COOKIE}=${order}; path=/; max-age=31536000; samesite=lax`;
}

/** Default order belongs to the caller (server order or attention order). */
export function orderRepositories<T>(
  repos: T[],
  order: RepoOrder,
  nameFor: (repo: T) => string,
  locale: string,
): T[] {
  if (order === "default") return repos;
  const collator = new Intl.Collator(locale, { sensitivity: "base" });
  return repos.slice().sort((a, b) => collator.compare(nameFor(a), nameFor(b)));
}
