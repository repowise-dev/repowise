/**
 * The drawing for a workspace with too many parts for boxes: the same bands,
 * with each part as a dot and its name, in even columns. A dot grows with how
 * many parts use it. Lines run from dot to dot, behind the names. Pure.
 */

import { OUTSIDE, connectionsOf, mapContent, type Band, type Connection } from "./connections";
import { boxDetail, TITLE_LINE, TITLE_STYLE, type DrawOptions, type Drawing, type DrawnBand, type DrawnPart } from "./draw-map";
import { nodeKind } from "./node-kinds";
import type { Curve, LaidLine, Placed } from "./system-layout";
import type { SystemPart, SystemView } from "./system-view";
import { fitText, type TextStyle } from "./text-fit";

export const DOT_NAME: TextStyle = { size: 13, weight: 500 };
export const DOT_LINE = 17;
/** Middle of the dot from the left of its place, and where the name starts. */
export const DOT_AT = 12;
export const DOT_TEXT = 27;

const DOT = { least: 3, most: 9 };
/** Used by this many, a part stands before the others, which go by name. */
const HUB = 10;
const COLUMN = { least: 96, most: 190, gap: 14 };
const NAME_LINES = 4;
const ROW_PAD = 11;
/** Middle of the dot from the top of its place: level with the first line of the name. */
export const DOT_DOWN = (ROW_PAD + DOT_LINE) / 2;
const TITLE_ROOM = 12;
const BAND_GAP = 26;
/** Rows a band shows before its button has the rest; one that says little shows fewer. */
const ROWS = 12;
const ROWS_FOLDED = 1;
/** Beside the title of a band with a button. */
const FOLD_ROOM = 110;
/** Past this many lines at rest, only those of the part looked at are drawn. */
const LINES_AT_REST = 400;

/** A band that goes on from the one above joins it: rows here say nothing about who calls whom. */
function joined(bands: readonly Band[]): Band[] {
  const out: Band[] = [];
  for (const band of bands) {
    const last = out.at(-1);
    if (band.title === null && last) last.parts = [...last.parts, ...band.parts];
    else out.push({ ...band });
  }
  return out;
}

/** How many parts use each one, over every kind of link but history, which is no use. */
function usersOf(view: SystemView): Map<string, number> {
  const users = new Map<string, Set<string>>();
  for (const l of [...view.links, ...view.others]) {
    if (l.role !== "history" && l.role !== "tables") users.set(l.provider, (users.get(l.provider) ?? new Set()).add(l.user));
  }
  return new Map([...users].map(([id, by]) => [id, by.size]));
}

/** From dot to dot: down the page, over the names of one row, or beside the dots of one column. */
function curveOf([ax, ay]: [number, number], [bx, by]: [number, number], ra: number, rb: number): Curve {
  if (ay === by) {
    const rise = Math.min(26, 12 + Math.abs(bx - ax) * 0.03);
    return [[ax, ay - ra], [ax, ay - ra - rise], [bx, by - rb - rise], [bx, by - rb]];
  }
  if (Math.abs(ax - bx) < 1) {
    const out = 12 + Math.min(8, (by - ay) * 0.02);
    return [[ax - ra, ay], [ax - ra - out, ay], [bx - rb - out, by], [bx - rb, by]];
  }
  const bend = (by - ay) * 0.5;
  return [[ax, ay + ra], [ax, ay + bend], [bx, by - bend], [bx, by - rb]];
}

/** The lines to draw. Links a filter leaves out are quiet: they show for the part that is chosen. */
function linesOf(view: SystemView, shown: readonly Connection[], here: ReadonlySet<string>): Map<string, Connection> {
  const lines = new Map(shown.map((l) => [l.id, l]));
  const packages = view.others.filter((l) => l.role === "packages" && here.has(l.user) && here.has(l.provider));
  for (const l of connectionsOf(packages)) if (!lines.has(l.id)) lines.set(l.id, { ...l, quiet: true });
  return lines;
}

/** How many columns fit. Most names set the width; a longer one wraps. */
function columnsFor(names: readonly string[], room: number, measure: DrawOptions["measure"]): { columns: number; width: number } {
  const widths = names.map((name) => measure(name, DOT_NAME)).sort((a, b) => a - b);
  const text = Math.min(COLUMN.most, Math.max(COLUMN.least, Math.ceil(widths[Math.floor(widths.length * 0.8)] ?? 0) + 2));
  const columns = Math.max(1, Math.floor(room / (DOT_TEXT + text + COLUMN.gap)));
  return { columns, width: Math.floor(room / columns) };
}

/** What stays drawn in a folded band: a part that is kept and, when it is the only one, all it touches. */
function touchedBy(keep: ReadonlySet<string>, lines: Iterable<Connection>): Set<string> {
  const touched = new Set(keep);
  if (keep.size !== 1) return touched;
  for (const l of lines) if (keep.has(l.from) || keep.has(l.to)) touched.add(l.from).add(l.to);
  return touched;
}

/** The parts of a band that show, and the number on its button: the rest, or all of the outside systems. */
function foldBand(band: Band, parts: readonly SystemPart[], columns: number, unfolded: boolean, touched: ReadonlySet<string>) {
  const limit = (band.folds || band.key === OUTSIDE ? ROWS_FOLDED : ROWS) * columns;
  const long = parts.length > limit;
  const open = !long || unfolded;
  const shown = open ? parts : parts.filter((p, i) => i < limit || touched.has(p.id));
  const rest = band.key === OUTSIDE ? parts.length : parts.length - (open ? limit : shown.length);
  return { shown, open, more: long ? rest : 0 };
}

/** The curve of a line between two dots, with room for its arrowheads. */
function layLine(l: Connection, boxes: ReadonlyMap<string, Placed>, dots: ReadonlyMap<string, number>): LaidLine | null {
  const from = boxes.get(l.from);
  const to = boxes.get(l.to);
  if (!from || !to) return null;
  const forward = from.y < to.y || (from.y === to.y && from.x <= to.x);
  const [top, bottom] = forward ? [l.from, l.to] : [l.to, l.from];
  const middle = (box: Placed): [number, number] => [box.x + DOT_AT, box.y + DOT_DOWN];
  const curve = curveOf(middle(boxes.get(top)!), middle(boxes.get(bottom)!), dots.get(top)! + 5, dots.get(bottom)! + 5);
  const both = l.arrows === "both";
  const one = l.arrows === "to";
  return { id: l.id, curves: [curve], forward, startArrow: both || (one && !forward), endArrow: both || (one && forward) };
}

export function drawRows(view: SystemView, { filter, room, measure, copy, opened, keep = new Set() }: DrawOptions): Drawing {
  const content = mapContent(view, filter, copy, true);
  const bands = joined(content.bands);
  const here = new Set(bands.flatMap((b) => b.parts));
  const lines = linesOf(view, content.lines, here);

  const users = usersOf(view);
  const usedBy = (id: string) => users.get(id) ?? 0;
  const dots = new Map([...here].map((id) => [id, Math.min(DOT.most, DOT.least + Math.sqrt(usedBy(id)) * 1.25)]));
  const first = (p: SystemPart) => (usedBy(p.id) >= HUB ? usedBy(p.id) : 0);
  const inOrder = (ids: readonly string[]) =>
    ids.map((id) => view.byId.get(id)!).sort((a, b) => first(b) - first(a) || a.label.localeCompare(b.label));

  const { columns, width } = columnsFor([...here].map((id) => view.byId.get(id)!.label), room, measure);
  const nameRoom = width - DOT_TEXT - COLUMN.gap;
  const touched = touchedBy(keep, lines.values());

  const boxes = new Map<string, Placed>();
  let y = 0;
  const drawn = bands.map((band): DrawnBand => {
    const { shown, open, more } = foldBand(band, inOrder(band.parts), columns, Boolean(opened?.has(band.key)), touched);
    const parts = shown.map((part): DrawnPart => {
      const name = fitText(part.label, nameRoom, NAME_LINES, (t) => measure(t, DOT_NAME)).lines;
      return { part, kind: nodeKind(part.kind), name, detail: [], said: boxDetail(part, copy) };
    });
    if (y) y += BAND_GAP;
    const top = y;
    const titleLines = band.title ? fitText(band.title.toUpperCase(), room - FOLD_ROOM, 3, (t) => measure(t, TITLE_STYLE)).lines : [];
    y += titleLines.length * TITLE_LINE + 8 + TITLE_ROOM;
    for (let i = 0; i < parts.length; i += columns) {
      const row = parts.slice(i, i + columns);
      const height = Math.max(...row.map((p) => p.name.length)) * DOT_LINE + ROW_PAD;
      row.forEach((p, at) => boxes.set(p.part.id, { x: at * width, y, width: width - COLUMN.gap, height }));
      y += height;
    }
    return { key: band.key, title: band.title, titleLines, x: 0, y: top, parts, more, open };
  });

  const laid = [...lines.values()].flatMap((l) => layLine(l, boxes, dots) ?? []);
  const titles = drawn.map((b) => ({ key: b.key, y: b.y! }));
  return { layout: { width: room, height: y, boxes, lines: laid, titles }, bands: drawn, lines, dots, crowded: content.lines.length > LINES_AT_REST };
}
