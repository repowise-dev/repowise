/**
 * Hints for a graphology batch attribute update (`updateEachNodeAttributes`,
 * `updateEachEdgeAttributes`) on a graph a Sigma instance is drawing.
 *
 * Sigma 3.0 answers a batch update whose hints name no layout field (x, y,
 * zIndex, type) with a partial repaint that skips indexation, which needs
 * every node and edge already in its program index. A scheduled full refresh
 * (`refresh({ schedule: true })`, `setSetting`, a window resize, a dropped
 * edge) empties the edge index until its frame runs, and a node added since
 * the last frame is not indexed yet. A batch update landing in that window
 * throws `Sigma: edge "<id>" can't be repaint` from inside a React effect,
 * which takes the whole view down.
 *
 * Naming `zIndex` makes Sigma re-reduce the items and re-index on the next
 * frame instead of repainting from the index, so the update never reads the
 * index at all. The cost is one indexing pass per batch update; these run on
 * a theme, colour mode or edge-type change, not per frame.
 *
 * Ceiling: this leans on Sigma 3.0's hint handling (checked against 3.0.3).
 * Recheck it when bumping Sigma.
 */
export function reindexingHints<A extends string>(...attributes: A[]): { attributes: (A | "zIndex")[] } {
  return { attributes: [...attributes, "zIndex"] };
}
