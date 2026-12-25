import { linkWay, type LinkWay, type RepoLink } from "./repo-links";

/** Repositories drawn before the rest are left to the system map. */
export const PICTURE_CAP = 8;

export const NODE_R = 21;
const NAME_CHARS = 15;
const NAME_LINE = 15;
const FONT = { name: 7.6, label: 6.2 };

export interface PictureNode {
  id: string;
  x: number;
  y: number;
  /** The name on as many lines as it needs, never cut. */
  lines: string[];
  text: { x: number; y: number; anchor: "start" | "middle" | "end" };
}

export interface PictureLine {
  from: string;
  to: string;
  /** It runs both ways. */
  both: boolean;
  way: LinkWay;
  count: number;
  path: string;
  /** Where its words fit without touching a name, a circle or other words; null when nowhere does. */
  label: { x: number; y: number } | null;
}

export interface Picture {
  width: number;
  height: number;
  nodes: PictureNode[];
  lines: PictureLine[];
}

type Point = { x: number; y: number };
type Box = { x: number; y: number; w: number; h: number };
type Pair = Pick<PictureLine, "from" | "to" | "both" | "way" | "count">;

/** A name on lines of up to `max` characters, broken after a separator where there is one. */
export function wrapName(name: string, max = NAME_CHARS): string[] {
  const lines: string[] = [];
  let rest = name;
  while (rest.length > max) {
    const at = Math.max(...["-", "_", ".", "/", " "].map((c) => rest.lastIndexOf(c, max - 1)));
    const cut = at > 2 ? at + 1 : max;
    lines.push(rest.slice(0, cut).trim());
    rest = rest.slice(cut);
  }
  return [...lines, rest];
}

/** One line per pair of repositories, pointing the way most of its links run. */
function pairs(links: readonly RepoLink[]): Pair[] {
  const byPair = new Map<string, RepoLink[]>();
  for (const l of links) {
    const key = [l.source, l.target].sort().join("\n");
    byPair.set(key, [...(byPair.get(key) ?? []), l]);
  }
  return [...byPair.values()].map((group) => {
    // A known use speaks for the pair before a likely shared database does.
    const sure = group.filter((l) => l.kind !== "db");
    const top = (sure.length ? sure : group).reduce((a, b) => (b.count > a.count ? b : a));
    const way = linkWay(top.kind)!;
    return {
      from: top.source,
      to: top.target,
      both: group.some((l) => l.source === top.target && linkWay(l.kind) === way),
      way,
      count: group.filter((l) => linkWay(l.kind) === way).reduce((n, l) => n + l.count, 0),
    };
  });
}

/**
 * The pairs drawn: the best connected repositories up to the cap, taken two at
 * a time so that each one drawn has a line.
 */
function drawnPairs(links: readonly RepoLink[]): { ids: string[]; drawn: Pair[] } {
  const all = pairs(links);
  const degree = new Map<string, number>();
  for (const l of all) for (const id of [l.from, l.to]) degree.set(id, (degree.get(id) ?? 0) + 1);
  const weight = (l: Pair) => degree.get(l.from)! + degree.get(l.to)!;
  const kept = new Set<string>();
  for (const l of [...all].sort((a, b) => weight(b) - weight(a))) {
    const both = new Set([...kept, l.from, l.to]);
    if (both.size <= PICTURE_CAP) both.forEach((id) => kept.add(id));
  }
  return { ids: [...kept].sort(), drawn: all.filter((l) => kept.has(l.from) && kept.has(l.to)) };
}

/** Linked repositories the picture leaves out. */
export function leftOut(links: readonly RepoLink[]): number {
  return new Set(links.flatMap((l) => [l.source, l.target])).size - drawnPairs(links).ids.length;
}

/** How far each repository sits from one nothing depends on: 0, 1 or 2. A cycle is cut where it is met. */
function columns(ids: readonly string[], lines: readonly Pair[]): Map<string, number> {
  const depth = new Map<string, number>();
  const open = new Set<string>();
  const visit = (id: string): number => {
    const known = depth.get(id);
    if (known !== undefined) return known;
    open.add(id);
    const above = lines.filter((l) => l.to === id && !open.has(l.from)).map((l) => visit(l.from) + 1);
    open.delete(id);
    const d = Math.min(Math.max(0, ...above), 2);
    depth.set(id, d);
    return d;
  };
  ids.forEach(visit);
  return depth;
}

/**
 * Where to draw `links` (from `dependencyLinks`): repositories in up to three
 * columns, each to the right of what depends on it. Three in a chain make a
 * triangle, so the line past the middle one has room.
 */
export function layoutPicture(links: readonly RepoLink[], labelOf: (line: Pair) => string): Picture {
  const { ids, drawn } = drawnPairs(links);
  const depth = columns(ids, drawn);
  const cols = [0, 1, 2].map((d) => ids.filter((id) => depth.get(id) === d)).filter((c) => c.length);
  const place =
    cols.length === 3 && cols.every((c) => c.length === 1)
      ? triangle(cols.map((c) => c[0]!))
      : cols.length === 2
        ? sideBySide(cols, drawn)
        : threeColumns(cols, drawn);

  const at = new Map(place.nodes.map((n) => [n.id, n]));
  const colOf = new Map(cols.flatMap((c, i) => c.map((id) => [id, i] as const)));
  const taken: Box[] = place.nodes.flatMap(nodeBoxes);
  const lines = drawn.map((l): PictureLine => {
    const span = Math.abs(colOf.get(l.from)! - colOf.get(l.to)!);
    const middle = span === 2 ? cols[1]!.map((id) => at.get(id)!) : [];
    const curves = route(at.get(l.from)!, at.get(l.to)!, span === 0, l.both, middle);
    const w = textWidth(labelOf(l), FONT.label) + 8;
    let label: Point | null = null;
    for (const p of [0.5, 0.4, 0.6, 0.3, 0.7].flatMap((t) => curves.map((c) => pointOn(c, t)))) {
      const box = { x: p.x - w / 2, y: p.y - 9, w, h: 16 };
      if (box.x < 0 || box.x + w > place.width || taken.some((b) => overlaps(b, box))) continue;
      taken.push(box);
      label = { x: p.x, y: p.y + 4 };
      break;
    }
    const path = curves.map(([a, b, c, d]) => `M${pt(a)}C${pt(b)} ${pt(c)} ${pt(d)}`).join("");
    return { ...l, path, label };
  });
  return { ...place, lines };
}

const pt = (p: Point) => `${round(p.x)} ${round(p.y)}`;
const round = (n: number) => Math.round(n * 10) / 10;

/** Wide scripts take about twice a Latin letter. */
export function textWidth(text: string, char: number): number {
  return [...text].reduce((w, c) => w + (c.charCodeAt(0) > 0x2e80 ? char * 1.9 : char), 0);
}

function overlaps(a: Box, b: Box): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

function nodeBoxes(n: PictureNode): Box[] {
  const w = Math.max(...n.lines.map((l) => textWidth(l, FONT.name)));
  const x = n.text.anchor === "middle" ? n.text.x - w / 2 : n.text.anchor === "end" ? n.text.x - w : n.text.x;
  return [
    { x: n.x - NODE_R, y: n.y - NODE_R, w: NODE_R * 2, h: NODE_R * 2 },
    { x, y: n.text.y - 12, w, h: n.lines.length * NAME_LINE },
  ];
}

type Placed = Pick<Picture, "width" | "height" | "nodes">;

function triangle(ids: string[]): Placed {
  const lines = ids.map((id) => wrapName(id));
  const top = Math.max(lines[0]!.length, lines[1]!.length) * NAME_LINE + NODE_R + 8;
  const low = top + 130;
  const above = (i: number, x: number): PictureNode => ({
    id: ids[i]!,
    x,
    y: top,
    lines: lines[i]!,
    text: { x, y: top - NODE_R - 9 - (lines[i]!.length - 1) * NAME_LINE, anchor: "middle" },
  });
  return {
    width: 400,
    height: low + NODE_R + 8 + lines[2]!.length * NAME_LINE,
    nodes: [above(0, 70), above(1, 330), below(ids[2]!, 200, low, lines[2]!)],
  };
}

function below(id: string, x: number, y: number, lines = wrapName(id)): PictureNode {
  return { id, x, y, lines, text: { x, y: y + NODE_R + 17, anchor: "middle" } };
}

/** Two columns, names on the outer sides. */
function sideBySide(cols: string[][], lines: readonly Pair[]): Placed {
  const pitch = Math.max(NODE_R * 2 + 12, ...cols.flat().map((id) => wrapName(id).length * NAME_LINE + 10));
  const height = Math.max(...cols.map((c) => c.length)) * pitch;
  const nodes = ordered(cols, lines).flatMap((col, i) =>
    col.map((id, k): PictureNode => {
      const x = i === 0 ? 150 : 310;
      const y = height / 2 + (k - (col.length - 1) / 2) * pitch;
      const name = wrapName(id);
      return {
        id,
        x,
        y,
        lines: name,
        text: {
          x: i === 0 ? x - NODE_R - 9 : x + NODE_R + 9,
          y: y + 5 - ((name.length - 1) * NAME_LINE) / 2,
          anchor: i === 0 ? "end" : "start",
        },
      };
    }),
  );
  return { width: 460, height, nodes };
}

/** Three columns, names under the circles; a line past the middle column runs above it. */
function threeColumns(cols: string[][], lines: readonly Pair[]): Placed {
  const most = Math.max(...cols.flat().map((id) => wrapName(id).length));
  const pitch = NODE_R * 2 + 24 + most * NAME_LINE;
  const rows = Math.max(...cols.map((c) => c.length));
  const top = 34;
  const nodes = ordered(cols, lines).flatMap((col, i) =>
    col.map((id, k) => below(id, 65 + i * 165, top + NODE_R + ((rows - col.length) / 2 + k) * pitch)),
  );
  return { width: 470, height: top + rows * pitch - 10, nodes };
}

/** Each column in the order of what it connects to in the one before, so fewer lines cross. */
function ordered(cols: string[][], lines: readonly Pair[]): string[][] {
  const row = new Map<string, number>();
  return cols.map((col) => {
    const mean = (id: string) => {
      const near = lines
        .flatMap((l) => (l.from === id ? [l.to] : l.to === id ? [l.from] : []))
        .flatMap((o) => row.get(o) ?? []);
      return near.length ? near.reduce((a, b) => a + b, 0) / near.length : col.length / 2;
    };
    const sorted = [...col].sort((a, b) => mean(a) - mean(b) || a.localeCompare(b));
    sorted.forEach((id, i) => row.set(id, i));
    return sorted;
  });
}

type Curve = [Point, Point, Point, Point];

/** From the right edge of one circle to the left of another, or the reverse, level at both ends. */
function level(a: Point, b: Point, gapA: number, gapB: number): Curve {
  const right = b.x > a.x ? 1 : -1;
  const from = { x: a.x + right * gapA, y: a.y };
  const to = { x: b.x - right * gapB, y: b.y };
  const mid = (from.x + to.x) / 2;
  return [from, { x: mid, y: from.y }, { x: mid, y: to.y }, to];
}

/** The line between two repositories; `middle` holds the ones a line past the middle column must miss. */
function route(a: PictureNode, b: PictureNode, sameColumn: boolean, both: boolean, middle: PictureNode[]): Curve[] {
  // Room for the arrowhead at an end that has one.
  const end = NODE_R + 5;
  const start = both ? end : NODE_R + 2;
  if (sameColumn) {
    // Level at both ends and wide enough to pass a name of NAME_CHARS.
    const out = 82;
    return [
      [
        { x: a.x + start, y: a.y },
        { x: a.x + out, y: a.y },
        { x: b.x + out, y: b.y },
        { x: b.x + end, y: b.y },
      ],
    ];
  }
  const nameAbove = (n: PictureNode) => n.text.y < n.y - NODE_R;
  if (nameAbove(a) !== nameAbove(b)) {
    // Between a top corner of the triangle and its lower one.
    const [top, low, gapTop, gapLow] = nameAbove(a) ? [a, b, start, end] : [b, a, end, start];
    const right = low.x > top.x ? 1 : -1;
    const down: Curve = [
      { x: top.x + right * gapTop * 0.35, y: top.y + gapTop * 0.94 },
      { x: top.x + right * 30, y: top.y + 70 },
      { x: low.x - right * 80, y: low.y - 16 },
      { x: low.x - right * gapLow, y: low.y - 4 },
    ];
    return [top === a ? down : (down.reverse() as Curve)];
  }
  if (middle.length === 0) return [level(a, b, start, end)];
  const want = (a.y + b.y) / 2;
  const gaps = [
    ...middle.map((n) => n.y - NODE_R - 7),
    Math.max(...middle.map((n) => n.text.y + n.lines.length * NAME_LINE)),
  ];
  const y = gaps.reduce((best, g) => (Math.abs(g - want) < Math.abs(best - want) ? g : best));
  const through = { x: middle[0]!.x, y };
  return [level(a, through, start, 0), level(through, b, 0, end)];
}

function pointOn([a, b, c, d]: Curve, t: number): Point {
  const u = 1 - t;
  const f = (k: "x" | "y") =>
    u * u * u * a[k] + 3 * u * u * t * b[k] + 3 * u * t * t * c[k] + t * t * t * d[k];
  return { x: round(f("x")), y: round(f("y")) };
}
