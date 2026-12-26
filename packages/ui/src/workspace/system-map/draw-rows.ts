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

export function drawRows(view: SystemView, { filter, room, measure, copy, opened, keep = new Set() }: DrawOptions): Drawing {
  const content = mapContent(view, filter, copy, true);
  const bands = joined(content.bands);
  const here = new Set(bands.flatMap((b) => b.parts));
  // Links a filter leaves out still show for the part that is chosen.
  const shown = new Set(content.lines.map((l) => l.id));
  const more = connectionsOf(view.others.filter((l) => l.role === "packages" && here.has(l.user) && here.has(l.provider))).filter((l) => !shown.has(l.id));
  const crowded = content.lines.length > LINES_AT_REST;
  const lines = new Map<string, Connection>([...content.lines, ...more.map((l) => ({ ...l, quiet: true }))].map((l) => [l.id, l]));

  const users = usersOf(view);
  const usedBy = (id: string) => users.get(id) ?? 0;
  const dots = new Map([...here].map((id) => [id, Math.min(DOT.most, DOT.least + Math.sqrt(usedBy(id)) * 1.25)]));
  const first = (p: SystemPart) => (usedBy(p.id) >= HUB ? usedBy(p.id) : 0);
  const inOrder = (ids: readonly string[]) =>
    ids.map((id) => view.byId.get(id)!).sort((a, b) => first(b) - first(a) || a.label.localeCompare(b.label));

  // Most names set the column; a longer one wraps.
  const widths = [...here].map((id) => measure(view.byId.get(id)!.label, DOT_NAME)).sort((a, b) => a - b);
  const text = Math.min(COLUMN.most, Math.max(COLUMN.least, Math.ceil(widths[Math.floor(widths.length * 0.8)] ?? 0) + 2));
  const columns = Math.max(1, Math.floor(room / (DOT_TEXT + text + COLUMN.gap)));
  const width = Math.floor(room / columns);
  const nameRoom = width - DOT_TEXT - COLUMN.gap;

  // What a chosen part touches is drawn, though its band is folded.
  const touched = new Set(keep);
  if (keep.size === 1) for (const l of lines.values()) if (keep.has(l.from) || keep.has(l.to)) touched.add(l.from).add(l.to);

  const boxes = new Map<string, Placed>();
  const titles: { key: string; y: number }[] = [];
  let y = 0;
  const drawn = bands.map((band): DrawnBand => {
    const all = inOrder(band.parts);
    const limit = (band.folds || band.key === OUTSIDE ? ROWS_FOLDED : ROWS) * columns;
    const long = all.length > limit;
    const open = !long || Boolean(opened?.has(band.key));
    const parts = (open ? all : all.filter((p, i) => i < limit || touched.has(p.id))).map((part): DrawnPart => {
      const name = fitText(part.label, nameRoom, NAME_LINES, (t) => measure(t, DOT_NAME)).lines;
      return { part, kind: nodeKind(part.kind), name, detail: [], said: boxDetail(part, copy) };
    });
    if (y) y += BAND_GAP;
    const top = y;
    const titleLines = band.title ? fitText(band.title.toUpperCase(), room - FOLD_ROOM, 3, (t) => measure(t, TITLE_STYLE)).lines : [];
    titles.push({ key: band.key, y: top });
    y += titleLines.length * TITLE_LINE + 8 + TITLE_ROOM;
    for (let i = 0; i < parts.length; i += columns) {
      const row = parts.slice(i, i + columns);
      const height = Math.max(...row.map((p) => p.name.length)) * DOT_LINE + ROW_PAD;
      row.forEach((p, at) => boxes.set(p.part.id, { x: at * width, y, width: width - COLUMN.gap, height }));
      y += height;
    }
    return { key: band.key, title: band.title, titleLines, x: 0, y: top, parts, more: long ? all.length - (open ? limit : parts.length) : 0, open };
  });

  const middle = (id: string): [number, number] => {
    const box = boxes.get(id)!;
    return [box.x + DOT_AT, box.y + DOT_DOWN];
  };
  const laid = [...lines.values()].flatMap((l): LaidLine[] => {
    if (!boxes.has(l.from) || !boxes.has(l.to)) return [];
    const [a, b] = [middle(l.from), middle(l.to)];
    const forward = a[1] < b[1] || (a[1] === b[1] && a[0] <= b[0]);
    const [top, bottom] = forward ? [l.from, l.to] : [l.to, l.from];
    // Room for the arrowhead.
    const curve = curveOf(middle(top), middle(bottom), dots.get(top)! + 5, dots.get(bottom)! + 5);
    const both = l.arrows === "both";
    return [{ id: l.id, curves: [curve], forward, startArrow: both || (l.arrows === "to" && !forward), endArrow: both || (l.arrows === "to" && forward) }];
  });
  return { layout: { width: room, height: y, boxes, lines: laid, titles }, bands: drawn, lines, dots, crowded };
}
