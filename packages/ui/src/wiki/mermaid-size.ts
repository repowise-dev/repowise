/** Natural size of a drawing, in CSS pixels. */
export interface DiagramSize {
  w: number;
  h: number;
}

/** A drawing as wide as any column, at a height `ratio` of its width. */
const wide = (ratio: number): DiagramSize => ({ w: 1200, h: 1200 * ratio });

// The layout constants mermaid-diagram.tsx gives mermaid (nodeSpacing,
// rankSpacing), and a 15px label's rough cost per character and per line.
const NODE_GAP = 60;
const RANK_GAP = 72;
const CHAR_W = 8;
const NODE_H = 56;
// Far past any diagram a reader can take in (hand-written and generated ones
// run to a few thousand characters, lines to a couple of hundred), and low
// enough that the scan below stays well under a frame.
const MAX_CHARS = 10_000;
const MAX_LINE = 400;

// Hyphens only inside an id, so `a-->b` keeps its arrow.
const ID = String.raw`[A-Za-z_]\w*(?:-\w+)*`;
const SKIP = /^\s*(?:%%|subgraph\b|end\b|direction\b|classDef\b|class\b|click\b|style\b|linkStyle\b)/;
const NODE = new RegExp(String.raw`(${ID})\s*[[({>]+"?(.*?)"?[\])}]+(?::::[\w-]+)?`, "g");
const BARE_ID = new RegExp(String.raw`^\s*(${ID})(?::::[\w-]+)?\s*$`);
// `-.label.->` first, so its label is not read as a node id.
const ARROW = /<?(?:-\.[^.\n]*\.->|[-.=]{2,}>?|-\.-+>?)(?:\|([^|]*)\|)?/g;

/** The longest line of a label once its markup is gone. */
function labelChars(label: string): number {
  return Math.max(0, ...label.split(/<br\s*\/?>/i).map((l) => l.replace(/<[^>]+>/g, "").trim().length));
}

/**
 * About the size mermaid will draw `chart` at, read off the source before
 * mermaid has loaded, so the frame can hold that space rather than grow under
 * the reader when the drawing lands.
 *
 * A guess, not a layout: flowcharts are ranked by longest path and sized from
 * their widest rank and their label lengths, sequence diagrams from their
 * participants and messages. A flowchart with subgraphs, and every other kind,
 * takes a typical width-to-height ratio. Measured on a corpus of generated and
 * hand-written diagrams this roughly halves the reflow; a real layout pass
 * (running mermaid's own) is the upgrade if that ever stops being enough.
 */
export function estimateDiagramSize(chart: string): DiagramSize {
  // `%%` directives and comments carry no layout, so the kind is the first
  // other line.
  const lines = chart.trim().split("\n").filter((l) => !/^\s*%%/.test(l));
  const head = lines[0]?.trim() ?? "";

  if (head.startsWith("sequenceDiagram")) {
    const parts = lines.filter((l) => /^\s*(?:participant|actor)\b/.test(l)).length || 2;
    const messages = lines.filter((l) => /-[->)x]/.test(l) && !/^\s*(?:participant|actor|note)\b/i.test(l)).length;
    return { w: parts * 160, h: 130 + messages * 50 };
  }

  const flow = /^(?:flowchart|graph)\s+(\w+)/.exec(head);
  if (!flow) return wide(0.5);
  const lr = flow[1] === "LR" || flow[1] === "RL";
  // Subgraphs, and charts too big to read cheaply during render: the ranking
  // is nodes x edges, and the label scan quadratic on a long unclosed line.
  const tooBig = chart.length > MAX_CHARS || lines.some((l) => l.length > MAX_LINE);
  if (tooBig || /^\s*subgraph\b/m.test(chart)) return wide(lr ? 0.3 : 0.62);

  const labels = new Map<string, number>();
  const edges: [string, string][] = [];
  let edgeLabel = 0;
  for (const line of lines.slice(1)) {
    if (SKIP.test(line)) continue;
    // Shapes collapse to their ids, so what is left is `a --> b --> c`.
    const bare = line.replace(NODE, (_, id: string, label: string) => {
      labels.set(id, Math.max(labels.get(id) ?? 0, labelChars(label)));
      return ` ${id} `;
    });
    // split() interleaves each arrow's `|label|` capture (undefined when it
    // has none) between the ids it separates.
    // `a --> b & c` fans out: each side of an arrow is a group of ids.
    const parts = bare.split(ARROW);
    const groups: string[][] = [];
    parts.forEach((part, i) => {
      if (i % 2) {
        if (part) edgeLabel = Math.max(edgeLabel, part.trim().length);
        return;
      }
      const ids = part.split("&").flatMap((p) => BARE_ID.exec(p)?.[1] ?? []);
      if (ids.length) groups.push(ids);
    });
    if (parts.length < 3) continue; // no arrow: a node definition only
    for (const id of groups.flat()) if (!labels.has(id)) labels.set(id, id.length);
    for (let i = 0; i + 1 < groups.length; i++) {
      for (const a of groups[i]!) for (const b of groups[i + 1]!) edges.push([a, b]);
    }
  }
  if (labels.size === 0) return wide(lr ? 0.3 : 0.62);

  // Longest-path ranks, relaxed at most once per node so a cycle cannot loop.
  const rank = new Map<string, number>([...labels.keys()].map((id) => [id, 0]));
  for (let pass = 0; pass < labels.size; pass++) {
    let moved = false;
    for (const [a, b] of edges) {
      const next = rank.get(a)! + 1;
      if (a !== b && next < labels.size && rank.get(b)! < next) {
        rank.set(b, next);
        moved = true;
      }
    }
    if (!moved) break;
  }
  const perRank = new Map<number, number>();
  for (const r of rank.values()) perRank.set(r, (perRank.get(r) ?? 0) + 1);
  const depth = perRank.size;
  const breadth = Math.max(...perRank.values());
  const nodeW =
    [...labels.values()].reduce((sum, chars) => sum + Math.min(chars, 40) * CHAR_W + 40, 0) / labels.size;

  if (lr) {
    const gap = RANK_GAP + Math.min(edgeLabel * 7, 300);
    return { w: depth * nodeW + (depth - 1) * gap, h: breadth * NODE_H + (breadth - 1) * NODE_GAP };
  }
  return {
    w: breadth * nodeW + (breadth - 1) * NODE_GAP,
    h: depth * NODE_H + (depth - 1) * (RANK_GAP + (edgeLabel ? 20 : 0)),
  };
}
