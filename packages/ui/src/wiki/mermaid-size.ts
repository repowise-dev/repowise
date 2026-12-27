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
// A keyword only as a whole word: `class-service --> db` is an edge.
const SKIP = /^\s*(?:%%|(?:subgraph|end|direction|classDef|class|click|style|linkStyle)(?![\w-]))/;
// A quoted label is read whole, so `["Parse (AST)"]` keeps its brackets.
const NODE = new RegExp(String.raw`(${ID})\s*[[({>]+(?:"([^"]*)"|(.*?))[\])}]+(?::::[\w-]+)?`, "g");
const BARE_ID = new RegExp(String.raw`^\s*(${ID})(?::::[\w-]+)?\s*$`);
// The text forms `-- label -->` and `-.label.->` first, so their label is
// not read as a node id. Two captures: the text label and the `|label|`.
const ARROW = /<?(?:--\s+([^\n]*?)\s*-->|-\.[^.\n]*\.->|[-.=]{2,}>?|-\.-+>?)(?:\|([^|]*)\|)?/g;
// `;` ends a statement, outside a quoted label.
const STATEMENT_END = /;(?=(?:[^"]*"[^"]*")*[^"]*$)/;

/** The longest line of a label once its markup is gone. */
function labelChars(label: string): number {
  return Math.max(0, ...label.split(/<br\s*\/?>/i).map((l) => l.replace(/<[^>]+>/g, "").trim().length));
}

/** A flowchart read as a graph: label length per node, edges, longest edge label. */
interface FlowGraph {
  labels: Map<string, number>;
  edges: [string, string][];
  edgeLabel: number;
}

/** One statement's arrows: each side is a group of ids (`a --> b & c` fans out). */
function readArrows(bare: string, graph: FlowGraph): void {
  // split() puts each arrow's two label captures (undefined when absent)
  // between the ids it separates.
  const parts = bare.split(ARROW);
  if (parts.length < 4) return; // no arrow: a node definition only
  const groups: string[][] = [];
  parts.forEach((part, i) => {
    if (i % 3) {
      if (part) graph.edgeLabel = Math.max(graph.edgeLabel, part.trim().length);
      return;
    }
    const ids = part.split("&").flatMap((p) => BARE_ID.exec(p)?.[1] ?? []);
    if (ids.length) groups.push(ids);
  });
  for (const id of groups.flat()) if (!graph.labels.has(id)) graph.labels.set(id, id.length);
  for (let i = 0; i + 1 < groups.length; i++) {
    for (const a of groups[i]!) for (const b of groups[i + 1]!) graph.edges.push([a, b]);
  }
}

function readFlowchart(statements: string[]): FlowGraph {
  const graph: FlowGraph = { labels: new Map(), edges: [], edgeLabel: 0 };
  for (const line of statements) {
    if (!line.trim() || SKIP.test(line)) continue;
    // Shapes collapse to their ids, so what is left is `a --> b --> c`.
    const bare = line.replace(NODE, (_, id: string, quoted?: string, plain?: string) => {
      graph.labels.set(id, Math.max(graph.labels.get(id) ?? 0, labelChars(quoted ?? plain ?? "")));
      return ` ${id} `;
    });
    readArrows(bare, graph);
  }
  return graph;
}

/** Longest-path ranks: how many ranks there are, and the most nodes in one. */
function rankSpread({ labels, edges }: FlowGraph): { depth: number; breadth: number } {
  // Relaxed at most once per node, so a cycle cannot loop.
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
  return { depth: perRank.size, breadth: Math.max(...perRank.values()) };
}

function flowchartSize(graph: FlowGraph, lr: boolean): DiagramSize {
  const { depth, breadth } = rankSpread(graph);
  const nodeW =
    [...graph.labels.values()].reduce((sum, chars) => sum + Math.min(chars, 40) * CHAR_W + 40, 0) /
    graph.labels.size;
  if (lr) {
    const gap = RANK_GAP + Math.min(graph.edgeLabel * 7, 300);
    return { w: depth * nodeW + (depth - 1) * gap, h: breadth * NODE_H + (breadth - 1) * NODE_GAP };
  }
  return {
    w: breadth * nodeW + (breadth - 1) * NODE_GAP,
    h: depth * NODE_H + (depth - 1) * (RANK_GAP + (graph.edgeLabel ? 20 : 0)),
  };
}

function sequenceSize(lines: string[]): DiagramSize {
  const parts = lines.filter((l) => /^\s*(?:participant|actor)\b/.test(l)).length || 2;
  const messages = lines.filter((l) => /-[->)x]/.test(l) && !/^\s*(?:participant|actor|note)\b/i.test(l)).length;
  return { w: parts * 160, h: 130 + messages * 50 };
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
  return readDiagram(chart).size;
}

// The width past which a drawing fitted to the prose column (about 760px) has
// labels too small to read.
const MAX_READABLE_W = 1100;
const LEFT_RIGHT = /^(\s*(?:flowchart|graph)\s+)(?:LR|RL)\b/m;

/**
 * `chart`, drawn top-down when left-to-right would shrink it past reading.
 *
 * Only a flowchart that gets narrower by turning is turned, so one stage that
 * fans out to many stays as written. Charts with subgraphs have no estimate
 * (see {@link estimateDiagramSize}) and stay as written too.
 */
export function orientForColumn(chart: string): string {
  const { size, graph } = readDiagram(chart);
  if (!graph || size.w <= MAX_READABLE_W || !LEFT_RIGHT.test(chart)) return chart;
  return flowchartSize(graph, false).w < size.w ? chart.replace(LEFT_RIGHT, "$1TB") : chart;
}

/** The estimated size, and the graph it was read from when there is one. */
function readDiagram(chart: string): { size: DiagramSize; graph?: FlowGraph } {
  // `%%` directives and comments carry no layout, so the kind is the first
  // other line.
  const lines = chart.trim().split("\n").filter((l) => !/^\s*%%/.test(l));
  const head = lines[0]?.trim() ?? "";
  if (head.startsWith("sequenceDiagram")) return { size: sequenceSize(lines) };

  const flow = /^(?:flowchart|graph)\s+(\w+)\s*;?(.*)$/.exec(head);
  if (!flow) return { size: wide(0.5) };
  const lr = flow[1] === "LR" || flow[1] === "RL";
  const ratio = wide(lr ? 0.3 : 0.62);
  // Subgraphs, and charts too big to read cheaply during render: the ranking
  // is nodes x edges, and the label scan quadratic on a long unclosed line.
  const tooBig = chart.length > MAX_CHARS || lines.some((l) => l.length > MAX_LINE);
  if (tooBig || /^\s*subgraph\b/m.test(chart)) return { size: ratio };

  const statements = [flow[2] ?? "", ...lines.slice(1)].flatMap((l) => l.split(STATEMENT_END));
  const graph = readFlowchart(statements);
  return graph.labels.size ? { size: flowchartSize(graph, lr), graph } : { size: ratio };
}
