import type { ActionHorizonKey } from "@repowise-dev/types/actions";

/**
 * A repository's full "Do next" list: its Overview, opened on the same time
 * frame, with the list expanded and scrolled to. The Overview reads
 * `horizon` and `actions=all`, and its "Do next" section carries `id="do-next"`.
 */
export function doNextHref(repoId: string, horizon: ActionHorizonKey): string {
  const query = new URLSearchParams({ horizon, actions: "all" });
  return `/repos/${encodeURIComponent(repoId)}/overview?${query.toString()}#do-next`;
}
