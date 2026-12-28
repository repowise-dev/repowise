/**
 * What the system page shows, as URL params: one part (`node`), the partner
 * whose evidence is open beside it (`with`), or one system (`system`). Links
 * written for the earlier canvas (`focus`, `edge`, `a`/`b`, `group`, `open`,
 * `lens=blast&from`) open on the part or system they named. Pure, no React.
 */

export interface SystemPageState {
  part: string | null;
  with: string | null;
  system: string | null;
}

export const WHOLE_SYSTEM: SystemPageState = { part: null, with: null, system: null };

/** Every param this page owns or takes over from an older link. */
const PARAMS = [
  ...["node", "with", "system"],
  ...["focus", "edge", "a", "b", "group", "band", "open", "lens", "from", "kinds", "view"],
];

/** An edge id is `source->target:kind`; service ids hold `::`, so the kind follows the last colon. */
function edgeEnds(id: string | null): [string, string] | null {
  const arrow = id?.indexOf("->") ?? -1;
  if (!id || arrow < 1) return null;
  return [id.slice(0, arrow), id.slice(arrow + 2, id.lastIndexOf(":"))];
}

export function parseSystemPage(get: (key: string) => string | null): SystemPageState {
  const pair = edgeEnds(get("edge")) ?? [get("a"), get("b")];
  const part = get("node") || get("focus") || pair[0] || (get("lens") === "blast" ? get("from") : null);
  if (part) return { part, with: get("with") || (part === pair[0] ? pair[1] : null) || null, system: null };
  // `open` listed groups in the order they were opened; "tray" was the unlinked drawer.
  const opened = get("open")?.split(",").filter((id) => id && id !== "tray").at(-1);
  return { ...WHOLE_SYSTEM, system: get("system") || get("group") || opened || null };
}

export function writeSystemPage(params: URLSearchParams, state: SystemPageState): void {
  for (const key of PARAMS) params.delete(key);
  if (state.part) {
    params.set("node", state.part);
    if (state.with) params.set("with", state.with);
  } else if (state.system) params.set("system", state.system);
}
