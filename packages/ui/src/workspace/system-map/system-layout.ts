/**
 * Where the map puts each box and line: bands top to bottom, each as many
 * rows as it needs. A line that passes a row gets a slot of its own between
 * the boxes there, so no line runs behind a part it does not link. Drawn at
 * real size for the room given. Pure.
 */

export interface LayoutBox {
  id: string;
  width: number;
  height: number;
}

export interface LayoutBand {
  key: string;
  /** Room for the band's title; 0 when it goes on from the band above. */
  titleHeight: number;
  boxes: LayoutBox[];
}

export interface LayoutLine {
  id: string;
  from: string;
  to: string;
  arrows: "to" | "both" | "none";
  /** Lines of one group that share an end may run together past a row. */
  group: string;
}

export type Point = [number, number];
/** A cubic curve: start, two controls, end. */
export type Curve = [Point, Point, Point, Point];

export interface LaidLine {
  id: string;
  curves: Curve[];
  startArrow: boolean;
  endArrow: boolean;
  /** The line's `from` is at its start. */
  forward: boolean;
}

export interface Placed {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface MapLayout {
  width: number;
  height: number;
  boxes: ReadonlyMap<string, Placed>;
  lines: LaidLine[];
  /** Top of each titled band. */
  titles: { key: string; y: number }[];
}

/** Room between two boxes of a row. */
export const GAP_X = 28;
/** Width of a slot for passing lines, and in a row that many lines pass. */
const SLOT = 18;
const SLOT_LEAST = 7;
/** Room above a row: with lines to it, and without. */
const GAP_LINES = 58;
const GAP_PLAIN = 20;
/** Extra room for each line that crosses, up to a limit. */
const GAP_PER_LINE = 1.5;
const GAP_EXTRA = 40;
const BAND_GAP = 40;
/** Room for the selection outline and a step number. */
const EDGE = 12;
const SWEEPS = 32;
/** Room before a box for the arrowhead. */
const ARROW = 5;
/** How far a line between two boxes of one row rises above it. */
const ARC = 30;
/** Between a title and a line beside it. */
const TITLE_ASIDE = 8;

/** Boxes of one width a row holds in `room` pixels. */
export function boxesPerRow(width: number, room: number): number {
  return Math.max(1, Math.floor((room - 2 * EDGE + GAP_X) / (width + GAP_X)));
}

interface Item {
  id: string;
  size: number;
}

interface Row {
  band: number;
  items: Item[];
}

interface Chain {
  line: LayoutLine;
  top: string;
  bottom: string;
  /** Slots passed on the way down. */
  via: string[];
  forward: boolean;
  /** Both ends stand in one row. */
  level: boolean;
}

/** Sort each band toward what it links to, before it is cut into rows. */
function orderBands(bands: readonly LayoutBand[], lines: readonly LayoutLine[]): LayoutBox[][] {
  const near = neighbours(lines.map((l) => [l.from, l.to]));
  const out = bands.map((b) => [...b.boxes]);
  const at = new Map<string, number>();
  const number = (row: LayoutBox[]) => row.forEach((b, i) => at.set(b.id, (i + 0.5) / row.length));
  out.forEach(number);
  for (let sweep = 0; sweep < 8; sweep++) {
    for (const row of sweep % 2 ? [...out].reverse() : out) {
      const want = new Map(row.map((b) => [b.id, mean((near.get(b.id) ?? []).map((n) => at.get(n)!)) ?? at.get(b.id)!]));
      row.sort((a, b) => want.get(a.id)! - want.get(b.id)!);
      number(row);
    }
  }
  return out;
}

const mean = (n: readonly number[]): number | null => (n.length ? n.reduce((a, b) => a + b, 0) / n.length : null);

function rowsOf(bands: readonly LayoutBand[], lines: readonly LayoutLine[], room: number): Row[] {
  return orderBands(bands, lines).flatMap((boxes, band) => {
    if (!boxes.length) return [];
    const per = boxesPerRow(Math.max(...boxes.map((b) => b.width)), room);
    // Even rows, so that a last box does not stand alone.
    const each = Math.ceil(boxes.length / Math.ceil(boxes.length / per));
    const rows: Row[] = [];
    for (let i = 0; i < boxes.length; i += each) rows.push({ band, items: boxes.slice(i, i + each).map((b) => ({ id: b.id, size: b.width + GAP_X })) });
    return rows;
  });
}

/** Give each line its slots. Lines of one group with a common end share them, on the side of the busier end. */
function chainsOf(rows: Row[], lines: readonly LayoutLine[], room: number): Chain[] {
  const rowOf = new Map(rows.flatMap((r, i) => r.items.map((b) => [b.id, i] as const)));
  const passing = lines.filter((l) => Math.abs(rowOf.get(l.from)! - rowOf.get(l.to)!) > 1);
  const busy = new Map<string, number>();
  for (const { from, to } of passing) for (const id of [from, to]) busy.set(id, (busy.get(id) ?? 0) + 1);
  const known = new Set<string>();
  const chains = lines.map((line) => {
    const forward = rowOf.get(line.from)! <= rowOf.get(line.to)!;
    const [top, bottom] = forward ? [line.from, line.to] : [line.to, line.from];
    const hub = (busy.get(top) ?? 0) >= (busy.get(bottom) ?? 0) ? top : bottom;
    const via: string[] = [];
    for (let r = rowOf.get(top)! + 1; r < rowOf.get(bottom)!; r++) {
      const slot = `\u0000${hub}\u0000${line.group}\u0000${r}`;
      via.push(slot);
      if (!known.has(slot)) rows[r]!.items.push({ id: slot, size: SLOT });
      known.add(slot);
    }
    return { line, top, bottom, via, forward, level: rowOf.get(top) === rowOf.get(bottom) };
  });
  for (const { items } of rows) {
    const slots = items.filter((i) => known.has(i.id));
    const free = room - 2 * EDGE + GAP_X - items.reduce((n, i) => n + (known.has(i.id) ? 0 : i.size), 0);
    for (const slot of slots) slot.size = Math.min(SLOT, Math.max(SLOT_LEAST, Math.floor(free / slots.length)));
  }
  return chains;
}

/** Each step of a line from one row to the next. */
function stepsOf(chains: readonly Chain[]): [string, string][] {
  return chains.flatMap((c) => {
    const path = c.level ? [] : [c.top, ...c.via, c.bottom];
    return path.slice(1).map((b, i): [string, string] => [path[i]!, b]);
  });
}

function neighbours(pairs: readonly (readonly [string, string])[]): Map<string, string[]> {
  const near = new Map<string, string[]>();
  for (const [a, b] of pairs) {
    near.set(a, [...(near.get(a) ?? []), b]);
    near.set(b, [...(near.get(b) ?? []), a]);
  }
  return near;
}

/** Put a row's items as near to where they want to be as their order and `side` allow. */
function settle(items: readonly Item[], want: ReadonlyMap<string, number>, side: number, x: Map<string, number>): void {
  const at: number[] = [];
  items.forEach((item, i) => {
    const after = i ? at[i - 1]! + (items[i - 1]!.size + item.size) / 2 : -Infinity;
    at.push(Math.max(want.get(item.id)!, after));
  });
  const drift = at.reduce((n, v, i) => n + v - want.get(items[i]!.id)!, 0) / items.length;
  let limit = side;
  for (let i = items.length - 1; i >= 0; i--) {
    at[i] = Math.min(at[i]! - drift, limit - items[i]!.size / 2);
    limit = at[i]! - items[i]!.size / 2;
  }
  limit = -side;
  items.forEach((item, i) => {
    const middle = Math.max(at[i]!, limit + item.size / 2);
    limit = middle + item.size / 2;
    x.set(item.id, middle);
  });
}

/** Middle of each item: drawn toward what it links to, kept apart from the ones beside it, with few crossings. */
function middles(rows: readonly Row[], chains: readonly Chain[], room: number): Map<string, number> {
  // No row goes past this on either side, so a row pulled to one end does not widen the drawing.
  const side = Math.max(room - 2 * EDGE + GAP_X, ...rows.map((r) => r.items.reduce((n, i) => n + i.size, 0))) / 2;
  const steps = stepsOf(chains);
  const near = neighbours(steps);
  const x = new Map<string, number>();
  const spreadOut = (items: readonly Item[]) => {
    let at = -items.reduce((n, i) => n + i.size, 0) / 2;
    for (const i of items) {
      x.set(i.id, at + i.size / 2);
      at += i.size;
    }
  };
  for (const row of rows) spreadOut(row.items);
  const linked = rows.filter((r) => r.items.some((i) => near.has(i.id)));
  const rowAt = new Map(rows.flatMap((r, i) => r.items.map((it) => [it.id, i] as const)));
  const byRow = new Map<number, [string, string][]>();
  for (const s of steps) byRow.set(rowAt.get(s[0])!, [...(byRow.get(rowAt.get(s[0])!) ?? []), s]);

  let best = new Map(x);
  let bestCost = Infinity;
  for (let sweep = 0; sweep < SWEEPS; sweep++) {
    for (const { items } of sweep % 2 ? [...linked].reverse() : linked) {
      const want = new Map(items.map((i) => [i.id, mean((near.get(i.id) ?? []).map((n) => x.get(n)!)) ?? x.get(i.id)!]));
      items.sort((a, b) => want.get(a.id)! - want.get(b.id)!);
      settle(items, want, side, x);
    }
    let cost = 2 * extent(linked, x).size;
    for (const [a, b] of steps) cost += Math.abs(x.get(a)! - x.get(b)!);
    for (const beside of byRow.values()) cost += 60 * crossings(beside, x);
    if (cost < bestCost) {
      bestCost = cost;
      best = new Map(x);
    }
  }
  // Rows nothing links to stand under the middle of the drawing.
  const { left, size } = extent(linked, best);
  for (const row of rows) if (!linked.includes(row)) for (const i of row.items) best.set(i.id, x.get(i.id)! + left + size / 2);
  return best;
}

function extent(rows: readonly Row[], x: ReadonlyMap<string, number>): { left: number; size: number } {
  let [left, right] = [Infinity, -Infinity];
  for (const { items } of rows) {
    for (const i of items) {
      left = Math.min(left, x.get(i.id)! - i.size / 2);
      right = Math.max(right, x.get(i.id)! + i.size / 2);
    }
  }
  return left === Infinity ? { left: 0, size: 0 } : { left, size: right - left };
}

function crossings(steps: readonly [string, string][], x: ReadonlyMap<string, number>): number {
  let n = 0;
  for (let i = 0; i < steps.length; i++) {
    for (let j = i + 1; j < steps.length; j++) {
      const [[a, b], [c, d]] = [steps[i]!, steps[j]!];
      if ((x.get(a)! - x.get(c)!) * (x.get(b)! - x.get(d)!) < 0) n += 1;
    }
  }
  return n;
}

/**
 * Where lines leave or reach each side of a box: side by side in the order of
 * where they go. Lines that run together past a row share one place.
 */
function portsOf(ends: readonly { box: string; key: string; toward: number }[], boxes: ReadonlyMap<string, Placed>): Map<string, number> {
  const byBox = new Map<string, Map<string, number>>();
  for (const { box, key, toward } of ends) byBox.set(box, (byBox.get(box) ?? new Map<string, number>()).set(key, toward));
  const out = new Map<string, number>();
  for (const [box, places] of byBox) {
    const { x, width } = boxes.get(box)!;
    const sorted = [...places].sort((a, b) => a[1] - b[1]);
    const gap = Math.min(18, (width - 40) / Math.max(1, sorted.length - 1));
    sorted.forEach(([key], i) => out.set(`${box}\u0000${key}`, x + width / 2 + (i - (sorted.length - 1) / 2) * gap));
  }
  return out;
}

const drop = ([ax, ay]: Point, [bx, by]: Point): Curve => {
  const bend = (by - ay) * 0.5;
  return [[ax, ay], [ax, ay + bend], [bx, by - bend], [bx, by]];
};

const straight = (x: number, y0: number, y1: number): Curve => drop([x, y0], [x, y1]);

/** Top and height of each row, with room above it for the lines that cross and for its band's title. */
function heightsOf(rows: readonly Row[], bands: readonly LayoutBand[], chains: readonly Chain[], rowOf: ReadonlyMap<string, number>, size: ReadonlyMap<string, LayoutBox>) {
  const above = rows.map(() => 0);
  for (const c of chains) for (let r = rowOf.get(c.top)! + (c.level ? 0 : 1); r <= rowOf.get(c.bottom)!; r++) above[r]! += 1;
  const tops: number[] = [];
  const heights: number[] = [];
  const titles: MapLayout["titles"] = [];
  let y = 0;
  rows.forEach((row, r) => {
    const { titleHeight, key } = bands[row.band]!;
    const extra = Math.min(GAP_EXTRA, above[r]! * GAP_PER_LINE);
    if (r === 0 || rows[r - 1]!.band !== row.band) {
      if (r) y += (titleHeight ? BAND_GAP : GAP_LINES) + extra;
      if (titleHeight) {
        titles.push({ key, y });
        y += titleHeight;
      }
      // A line inside the row rises into the title's room.
      if (chains.some((c) => c.level && rowOf.get(c.top) === r)) y += ARC - 8;
    } else y += above[r] ? GAP_LINES + extra : GAP_PLAIN;
    const height = Math.max(...row.items.map((i) => size.get(i.id)?.height ?? 0));
    tops.push(y);
    heights.push(height);
    y += height;
  });
  return { tops, heights, titles, height: y };
}

/** Where the boxes and slots stand. */
interface Grid {
  boxes: ReadonlyMap<string, Placed>;
  tops: readonly number[];
  heights: readonly number[];
  rowOf: ReadonlyMap<string, number>;
  xOf: (id: string) => number;
}

type Ports = ReadonlyMap<string, number>;

/** What a line shares its place on a box with: its first slot there, or nothing but itself. */
const placeOf = (slot: string | undefined, line: LayoutLine) => slot ?? line.id;

const leavingAt = (chains: readonly Chain[], { xOf, boxes }: Grid): Ports =>
  portsOf(
    chains.filter((c) => !c.level).map((c) => ({ box: c.top, key: placeOf(c.via[0], c.line), toward: xOf(c.via[0] ?? c.bottom) })),
    boxes,
  );

const reachingAt = (chains: readonly Chain[], { xOf, boxes }: Grid): Ports =>
  portsOf(
    chains.flatMap((c) =>
      c.level
        ? [
            { box: c.top, key: c.line.id, toward: xOf(c.bottom) },
            { box: c.bottom, key: c.line.id, toward: xOf(c.top) },
          ]
        : [{ box: c.bottom, key: placeOf(c.via.at(-1), c.line), toward: xOf(c.via.at(-1) ?? c.top) }],
    ),
    boxes,
  );

/** A line between two boxes of one row, over its top. `ends` is the room each end leaves for an arrowhead. */
function arcOf({ line, top, bottom }: Chain, { boxes }: Grid, reaching: Ports, [start, end]: [number, number]): Curve {
  const [ax, bx] = [reaching.get(`${top}\u0000${line.id}`)!, reaching.get(`${bottom}\u0000${line.id}`)!];
  const y = boxes.get(top)!.y;
  const peak = y - ARC - 8;
  return [[ax, y - start], [ax, peak], [bx, peak], [bx, y - end]];
}

/** A line down from one row to another, straight through its slots. */
function curvesOf({ line, top, bottom, via }: Chain, { boxes, tops, heights, rowOf, xOf }: Grid, { leaving, reaching }: { leaving: Ports; reaching: Ports }, [start, end]: [number, number]): Curve[] {
  const a = boxes.get(top)!;
  const curves: Curve[] = [];
  let from: Point = [leaving.get(`${top}\u0000${placeOf(via[0], line)}`)!, a.y + a.height + start];
  via.forEach((slot, i) => {
    const r = rowOf.get(top)! + 1 + i;
    const x = xOf(slot);
    const under = tops[r]! + heights[r]!;
    curves.push(drop(from, [x, tops[r]!]), straight(x, tops[r]!, under));
    from = [x, under];
  });
  curves.push(drop(from, [reaching.get(`${bottom}\u0000${placeOf(via.at(-1), line)}`)!, boxes.get(bottom)!.y - end]));
  return curves;
}

/** `least` is a width the drawing takes even when its boxes need less, for text beside them. */
export function layoutMap(bands: readonly LayoutBand[], lines: readonly LayoutLine[], room: number, least = 0): MapLayout {
  const size = new Map(bands.flatMap((b) => b.boxes.map((box) => [box.id, box] as const)));
  const rows = rowsOf(bands, lines, room);
  const chains = chainsOf(rows, lines, room);
  const x = middles(rows, chains, room);
  const rowOf = new Map(rows.flatMap((r, i) => r.items.map((it) => [it.id, i] as const)));
  const { tops, heights, titles, height } = heightsOf(rows, bands, chains, rowOf, size);

  const taken = extent(rows, x);
  const spare = Math.max(0, least + GAP_X - taken.size);
  const all = { left: taken.left - spare / 2, size: taken.size + spare };
  const boxes = new Map<string, Placed>();
  rows.forEach((row, r) => {
    for (const item of row.items) {
      const box = size.get(item.id);
      if (box) boxes.set(item.id, { x: Math.round(x.get(item.id)! - all.left - box.width / 2 - GAP_X / 2 + EDGE), y: tops[r]!, width: box.width, height: heights[r]! });
    }
  });
  const xOf = (slot: string) => x.get(slot)! - all.left - GAP_X / 2 + EDGE;

  const at: Grid = { boxes, tops, heights, rowOf, xOf };
  const ports = { leaving: leavingAt(chains, at), reaching: reachingAt(chains, at) };
  const laid = chains.map<LaidLine>((chain) => {
    const { line, forward } = chain;
    const startArrow = line.arrows === "both" || (line.arrows === "to" && !forward);
    const endArrow = line.arrows === "both" || (line.arrows === "to" && forward);
    const ends: [number, number] = [startArrow ? ARROW : 0, endArrow ? ARROW : 0];
    return { id: line.id, forward, startArrow, endArrow, curves: chain.level ? [arcOf(chain, at, ports.reaching, ends)] : curvesOf(chain, at, ports, ends) };
  });
  return { width: Math.ceil(all.size - GAP_X + 2 * EDGE), height: Math.ceil(height + EDGE), boxes, lines: laid, titles };
}

export function pathOf(curves: readonly Curve[]): string {
  const at = ([x, y]: Point) => `${round(x)} ${round(y)}`;
  return `M${at(curves[0]![0])}${curves.map(([, b, c, d]) => `C${at(b)} ${at(c)} ${at(d)}`).join("")}`;
}

const round = (n: number) => Math.round(n * 10) / 10;

export function pointOn([a, b, c, d]: Curve, t: number): Point {
  const u = 1 - t;
  const mix = (i: 0 | 1) => u ** 3 * a[i] + 3 * u * u * t * b[i] + 3 * u * t * t * c[i] + t ** 3 * d[i];
  return [mix(0), mix(1)];
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

const meet = (a: Rect, b: Rect) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

/** Where to try a label on a curve, best first. */
const TRIES = [0.5, 0.62, 0.38, 0.72, 0.28, 0.8, 0.2];

/** How far right of its place a title moves so that no line runs behind it. It stays when nothing is free in the left half of `room`. */
export function clearLeft(lines: readonly LaidLine[], title: Rect, room: number): number {
  const taken = lines
    .flatMap(({ curves }) => curves)
    .flatMap((c) => {
      if (Math.min(...c.map((p) => p[1])) > title.y + title.height || Math.max(...c.map((p) => p[1])) < title.y) return [];
      const xs = Array.from({ length: 41 }, (_, i) => pointOn(c, i / 40)).flatMap(([x, y]) => (y >= title.y - 2 && y <= title.y + title.height + 2 ? [x] : []));
      return xs.length ? [[Math.min(...xs) - TITLE_ASIDE, Math.max(...xs) + TITLE_ASIDE] as const] : [];
    })
    .sort((a, b) => a[0] - b[0]);
  let x = title.x;
  for (const [left, right] of taken) if (left < x + title.width && right > x) x = Math.ceil(right);
  return x <= room / 2 && x + title.width <= room ? x : title.x;
}

/**
 * A place on its line for each label, clear of every box and of the labels
 * before it. A label with no such place is left out: the panel has its words.
 */
export function placeLabels(labels: readonly { id: string; width: number; height: number; curves: readonly Curve[] }[], taken: readonly Rect[]): Map<string, Point> {
  const out = new Map<string, Point>();
  const used: Rect[] = [...taken];
  for (const { id, width, height, curves } of labels) {
    const spot = [...curves]
      .sort((a, b) => Math.abs(b[3][1] - b[0][1]) - Math.abs(a[3][1] - a[0][1]))
      .flatMap((curve) => TRIES.map((t) => pointOn(curve, t)))
      .find(([x, y]) => used.every((r) => !meet(r, { x: x - width / 2 - 2, y: y - height / 2, width: width + 4, height })));
    if (!spot) continue;
    out.set(id, spot);
    used.push({ x: spot[0] - width / 2 - 2, y: spot[1] - height / 2, width: width + 4, height });
  }
  return out;
}
