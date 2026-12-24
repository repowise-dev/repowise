/**
 * Where the drawing puts each box and line: columns left to right, callers
 * before what they call, and a slot of its own in every column a long line
 * passes, so no line runs through a box. Drawn at real size, never scaled:
 * null when it does not fit, and the page lists systems instead.
 *
 * Small and synchronous on purpose, where the graph canvases use ELK: whether
 * a drawing fits has to be known before the first paint.
 */

/** A box is as wide as its longest name needs, within these. */
export const BOX_WIDTH = 188;
const BOX_MAX = 240;
export const BOX_HEIGHT = 52;
const ROW = 70;
/** Room between two columns, for the lines. */
const GAP_MIN = 36;
const GAP_MAX = 92;
const MARGIN_Y = 16;
/** Room for the selection outline at the sides. */
const MARGIN_X = 5;
/** The share of a row a passing line takes. */
const SLOT = 0.3;
const SWEEPS = 40;
/** Taller than a screen is a list, not a picture. */
export const DRAWING_MAX_HEIGHT = 860;

export interface LayoutLine {
  id: string;
  from: string;
  to: string;
  /** Where the arrowheads go; at `to` when not said. */
  arrows?: "to" | "both" | "none";
}

export interface SystemLayout {
  width: number;
  height: number;
  boxWidth: number;
  boxes: Map<string, { x: number; y: number }>;
  /** One path per line, left to right, with room left for an arrowhead at the ends that carry one. */
  lines: { id: string; path: string; startArrow: boolean; endArrow: boolean }[];
}

/** A line with its left and right end, once every line that closes a loop is turned around. */
interface Span {
  id: string;
  left: string;
  right: string;
  startArrow: boolean;
  endArrow: boolean;
}

/** Turn around the lines that close a loop, so columns exist. */
function untangle(ids: readonly string[], lines: readonly LayoutLine[]): Span[] {
  const out = new Map<string, LayoutLine[]>(ids.map((id) => [id, []]));
  const called = new Set(lines.map((l) => l.to));
  for (const l of lines) out.get(l.from)!.push(l);
  const state = new Map<string, "open" | "done">();
  const back = new Set<LayoutLine>();
  const visit = (id: string) => {
    state.set(id, "open");
    for (const l of out.get(id)!) {
      const seen = state.get(l.to);
      if (seen === "open") back.add(l);
      else if (!seen) visit(l.to);
    }
    state.set(id, "done");
  };
  // Parts nothing calls first, so a loop is broken where it returns to its start.
  for (const id of [...ids.filter((i) => !called.has(i)), ...ids]) if (!state.has(id)) visit(id);
  return lines.map((l) => {
    const { id, from, to, arrows = "to" } = l;
    const atFrom = arrows === "both";
    const atTo = arrows !== "none";
    return back.has(l)
      ? { id, left: to, right: from, startArrow: atTo, endArrow: atFrom }
      : { id, left: from, right: to, startArrow: atFrom, endArrow: atTo };
  });
}

/** Each box one column right of the furthest box pointing at it. */
function columnsOf(ids: readonly string[], spans: readonly Span[]): Map<string, number> {
  const before = new Map<string, string[]>(ids.map((id) => [id, []]));
  const after = new Map<string, string[]>(ids.map((id) => [id, []]));
  for (const s of spans) {
    before.get(s.right)!.push(s.left);
    after.get(s.left)!.push(s.right);
  }
  const column = new Map<string, number>();
  const place = (id: string): number => {
    const known = column.get(id);
    if (known !== undefined) return known;
    const at = Math.max(-1, ...before.get(id)!.map(place)) + 1;
    column.set(id, at);
    return at;
  };
  ids.forEach(place);
  // A box nothing points at moves next to the first box it points at.
  for (const id of ids) {
    if (before.get(id)!.length === 0) column.set(id, Math.max(0, Math.min(...after.get(id)!.map((n) => column.get(n)!)) - 1));
  }
  return column;
}

interface Slots {
  columns: string[][];
  size: Map<string, number>;
  near: Map<string, string[]>;
  /** The slots each line passes, left to right. */
  via: Map<string, string[]>;
}

function slotsOf(ids: readonly string[], spans: readonly Span[], column: ReadonlyMap<string, number>): Slots {
  const slots: Slots = { columns: [], size: new Map(), near: new Map(), via: new Map() };
  const put = (id: string, col: number, size: number) => {
    (slots.columns[col] ??= []).push(id);
    slots.size.set(id, size);
    slots.near.set(id, []);
  };
  for (const id of ids) put(id, column.get(id)!, 1);
  for (const s of spans) {
    const via: string[] = [];
    let last = s.left;
    const join = (next: string) => {
      slots.near.get(last)!.push(next);
      slots.near.get(next)!.push(last);
      last = next;
    };
    for (let col = column.get(s.left)! + 1; col < column.get(s.right)!; col++) {
      const slot = `\u0000${s.id}\u0000${col}`;
      put(slot, col, SLOT);
      via.push(slot);
      join(slot);
    }
    join(s.right);
    slots.via.set(s.id, via);
  }
  return slots;
}

/** Rows, in units of one box: each slot drawn toward its neighbours, kept apart from the ones beside it. */
function rowsOf({ columns, size, near }: Slots): Map<string, number> {
  const y = new Map<string, number>();
  for (const col of columns) col.forEach((id, i) => y.set(id, i - col.length / 2));
  let best = new Map(y);
  let bestCost = Infinity;
  for (let sweep = 0; sweep < SWEEPS; sweep++) {
    for (const col of sweep % 2 ? columns : [...columns].reverse()) {
      const want = new Map(
        col.map((id) => {
          const around = near.get(id)!;
          return [id, around.reduce((sum, n) => sum + y.get(n)!, 0) / around.length];
        }),
      );
      col.sort((a, b) => want.get(a)! - want.get(b)!);
      const at: number[] = [];
      col.forEach((id, i) => {
        const above = i ? at[i - 1]! + (size.get(col[i - 1]!)! + size.get(id)!) / 2 : -Infinity;
        at.push(Math.max(want.get(id)!, above));
      });
      const drift = at.reduce((sum, v, i) => sum + v - want.get(col[i]!)!, 0) / col.length;
      col.forEach((id, i) => y.set(id, at[i]! - drift));
    }
    let cost = 3 * spread(y);
    for (const [id, around] of near) for (const n of around) cost += Math.abs(y.get(id)! - y.get(n)!);
    if (cost < bestCost) {
      bestCost = cost;
      best = new Map(y);
    }
  }
  return best;
}

function spread(y: ReadonlyMap<string, number>): number {
  const all = [...y.values()];
  return Math.max(...all) - Math.min(...all);
}

/** Lines leave and reach a box side by side, in the order of where they go. */
function ports(spans: readonly Span[], end: "left" | "right", nextY: (s: Span) => number): Map<string, number> {
  const byBox = new Map<string, Span[]>();
  for (const s of spans) byBox.set(s[end], [...(byBox.get(s[end]) ?? []), s]);
  const offset = new Map<string, number>();
  for (const at of byBox.values()) {
    at.sort((a, b) => nextY(a) - nextY(b));
    const gap = Math.min(8, 36 / at.length);
    at.forEach((s, i) => offset.set(s.id, (i - (at.length - 1) / 2) * gap));
  }
  return offset;
}

/** Room before a box for the arrowhead. */
const ARROW = 7;

function pathOf(points: readonly [number, number][]): string {
  const [first, ...rest] = points;
  let [cx, cy] = first!;
  let d = `M${cx} ${cy}`;
  for (const [x, y] of rest) {
    const half = (x - cx) / 2;
    d += `C${cx + half} ${cy} ${x - half} ${y} ${x} ${y}`;
    [cx, cy] = [x, y];
  }
  return d;
}

/**
 * Lay out the boxes that have lines, inside `room` pixels; null when they do not
 * fit at real size. Boxes grow toward `wanted` pixels when the columns leave room.
 */
export function layoutSystem(ids: readonly string[], lines: readonly LayoutLine[], room: number, wanted = BOX_WIDTH): SystemLayout | null {
  if (ids.length === 0 || lines.length === 0) return null;
  const spans = untangle(ids, lines);
  const column = columnsOf(ids, spans);
  const gaps = Math.max(...column.values());
  const fits = Math.floor((room - 2 * MARGIN_X - gaps * GAP_MIN) / (gaps + 1));
  if (fits < BOX_WIDTH) return null;
  const boxWidth = Math.max(BOX_WIDTH, Math.min(wanted, BOX_MAX, fits));
  const slots = slotsOf(ids, spans, column);
  const tallest = Math.max(...slots.columns.map((c) => c.reduce((sum, id) => sum + slots.size.get(id)!, 0)));
  if (tallest * ROW > DRAWING_MAX_HEIGHT) return null;

  const rows = rowsOf(slots);
  const height = Math.round(spread(rows) * ROW) + BOX_HEIGHT + 2 * MARGIN_Y;
  if (height > DRAWING_MAX_HEIGHT) return null;

  const step = Math.min(boxWidth + GAP_MAX, (room - 2 * MARGIN_X - boxWidth) / Math.max(1, gaps));
  const top = Math.min(...rows.values());
  const xOf = (col: number) => Math.round(MARGIN_X + col * step);
  const yOf = (slot: string) => Math.round((rows.get(slot)! - top) * ROW) + MARGIN_Y;
  const mid = (slot: string) => yOf(slot) + BOX_HEIGHT / 2;

  const leaving = ports(spans, "left", (s) => mid(slots.via.get(s.id)![0] ?? s.right));
  const reaching = ports(spans, "right", (s) => mid(slots.via.get(s.id)!.at(-1) ?? s.left));
  return {
    width: xOf(gaps) + boxWidth + MARGIN_X,
    height,
    boxWidth,
    boxes: new Map(ids.map((id) => [id, { x: xOf(column.get(id)!), y: yOf(id) }])),
    lines: spans.map((s) => {
      const start = column.get(s.left)!;
      const points: [number, number][] = [
        [xOf(start) + boxWidth + (s.startArrow ? ARROW : 0), mid(s.left) + leaving.get(s.id)!],
      ];
      slots.via.get(s.id)!.forEach((slot, i) => {
        const x = xOf(start + 1 + i);
        points.push([x, mid(slot)], [x + boxWidth, mid(slot)]);
      });
      points.push([xOf(column.get(s.right)!) - (s.endArrow ? ARROW : 0), mid(s.right) + reaching.get(s.id)!]);
      return { id: s.id, path: pathOf(points), startArrow: s.startArrow, endArrow: s.endArrow };
    }),
  };
}
