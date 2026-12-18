/**
 * Which knowledge-graph cards the "since" mode lights.
 *
 * The briefing ranks every component a window touched and marks its top few
 * (`highlight`, at most 5-7 and never more than half). Each component covers a
 * directory (`root`). A card is lit when the deepest touched component whose
 * root contains its path is a highlighted one, so a lit folder's own files
 * light with it while a touched but unhighlighted sub-component inside it
 * stays faint. When no card lies inside a root (a folder the map folds into a
 * deeper one, or one it does not draw), the deepest folder card containing
 * the root lights instead.
 *
 * Every ancestor of a lit card (its layer, group, parent folders) is kept at
 * full strength too, so from the top of the map the reader sees which layers
 * contain something lit and can zoom toward it; their other children stay
 * faint. A highlighted component with no root, or one covering the whole
 * repository (`.`), lights nothing: lighting the root would light every card.
 * It is listed beside the map instead.
 */

import type { ZoomNode } from "@repowise-dev/ui/zoom";
import type { ChangeBriefingResponse } from "@/lib/api/changes";

type Ranked = ChangeBriefingResponse["ranked"][number];

export interface SinceLight {
  /** Cards drawn at full strength (lit, their ancestors); null when nothing lit. */
  highlightIds: Set<string> | null;
  /** Lit card id -> the highlighted component it belongs to. */
  ownerOf: Map<string, string>;
  /** Highlighted component -> its top-most lit card, to select or fly to. */
  cardOf: Map<string, string>;
  /** Highlighted components that light no card. */
  unplaced: string[];
}

/** A component root as a map path: no trailing slash, `""` for the whole repo, null for none. */
export function normalizeRoot(root: string | null | undefined): string | null {
  if (root == null) return null;
  const trimmed = root.trim().replace(/\\/g, "/").replace(/^\.\/+/, "").replace(/\/+$/, "");
  return trimmed === "." ? "" : trimmed;
}

function within(path: string, root: string): boolean {
  return path === root || path.startsWith(`${root}/`);
}

/** The deepest touched root containing `path`, longest root first in `roots`. */
function owner(path: string, roots: readonly Ranked[]): Ranked | undefined {
  return roots.find((r) => within(path, normalizeRoot(r.root)!));
}

/** The deepest folder card whose path contains `root`, when no card lies inside it. */
function containingFolder(nodes: readonly ZoomNode[], root: string): ZoomNode | undefined {
  let best: ZoomNode | undefined;
  for (const n of nodes) {
    if (n.kind !== "folder" || !n.path || !within(root, n.path)) continue;
    if (!best || n.path.length > best.path.length) best = n;
  }
  return best;
}

function addAncestors(lit: Iterable<string>, byId: Map<string, ZoomNode>, out: Set<string>): void {
  for (const id of lit) {
    let parent = byId.get(id)?.parent_id ?? null;
    while (parent && !out.has(parent)) {
      out.add(parent);
      parent = byId.get(parent)?.parent_id ?? null;
    }
  }
}

function keepTopmost(cardOf: Map<string, string>, component: string, node: ZoomNode, byId: Map<string, ZoomNode>): void {
  const current = cardOf.get(component);
  if (!current || node.level < (byId.get(current)?.level ?? Infinity)) cardOf.set(component, node.id);
}

/** Lit cards by the deepest touched root containing them; the components they light. */
function litByRoot(nodes: readonly ZoomNode[], ranked: readonly Ranked[], byId: Map<string, ZoomNode>) {
  // Repo-wide components own nothing here, or they would claim every card.
  const roots = ranked
    .filter((r) => normalizeRoot(r.root))
    .sort((a, b) => normalizeRoot(b.root)!.length - normalizeRoot(a.root)!.length);
  const ownerOf = new Map<string, string>();
  const cardOf = new Map<string, string>();
  for (const n of nodes) {
    if (!n.path || (n.kind !== "folder" && n.kind !== "file")) continue;
    const r = owner(n.path, roots);
    if (!r?.highlight) continue;
    ownerOf.set(n.id, r.component);
    keepTopmost(cardOf, r.component, n, byId);
  }
  return { ownerOf, cardOf };
}

/** Highlighted components no card lies inside: their containing folder, else listed as unplaced. */
function placeRest(
  nodes: readonly ZoomNode[],
  ranked: readonly Ranked[],
  ownerOf: Map<string, string>,
  cardOf: Map<string, string>,
): string[] {
  const unplaced: string[] = [];
  for (const r of ranked) {
    if (!r.highlight || cardOf.has(r.component)) continue;
    const root = normalizeRoot(r.root);
    const folder = root ? containingFolder(nodes, root) : undefined;
    if (!folder) {
      unplaced.push(r.component);
      continue;
    }
    // A folder a deeper highlighted component already lit keeps its owner.
    if (!ownerOf.has(folder.id)) ownerOf.set(folder.id, r.component);
    cardOf.set(r.component, folder.id);
  }
  return unplaced;
}

export function sinceLight(nodes: readonly ZoomNode[], ranked: readonly Ranked[]): SinceLight {
  const byId = new Map(nodes.map((n) => [n.id, n] as const));
  const { ownerOf, cardOf } = litByRoot(nodes, ranked, byId);
  const unplaced = placeRest(nodes, ranked, ownerOf, cardOf);
  if (ownerOf.size === 0) return { highlightIds: null, ownerOf, cardOf, unplaced };
  const highlightIds = new Set(ownerOf.keys());
  addAncestors(ownerOf.keys(), byId, highlightIds);
  return { highlightIds, ownerOf, cardOf, unplaced };
}

/**
 * The highlighted components a card stands for: the one that owns it, then any
 * whose directory the map folds into it (their panel entries select it too).
 */
export function componentsOf(light: SinceLight | null, cardId: string): string[] {
  if (!light) return [];
  const out = new Set<string>();
  const owner = light.ownerOf.get(cardId);
  if (owner) out.add(owner);
  for (const [component, card] of light.cardOf) if (card === cardId) out.add(component);
  return [...out];
}
