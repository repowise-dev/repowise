/**
 * The welcome tour opens from a link: the repo overview with `?tour=1`, or
 * `?tour=agent` to open on the agent step. The welcome dialog listens for this
 * query param on the overview route, opens itself, and removes the param once
 * it has.
 */
export const TOUR_QUERY_PARAM = "tour";

/** The step a tour link opens on, or null when the query asks for no tour. */
export function tourStart(search: string): "repo" | "agent" | null {
  const value = new URLSearchParams(search).get(TOUR_QUERY_PARAM);
  if (value === "1") return "repo";
  if (value === "agent") return "agent";
  return null;
}

export function tourHref(repoId: string, start: "repo" | "agent" = "repo"): string {
  const value = start === "agent" ? "agent" : "1";
  return `/repos/${encodeURIComponent(repoId)}/overview?${TOUR_QUERY_PARAM}=${value}`;
}
