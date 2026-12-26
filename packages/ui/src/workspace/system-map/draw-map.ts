/**
 * The drawing as data: each part's words fitted to its outline, every band
 * as wide as its longest name needs, and the layout of it all. A name wraps
 * before it is shortened, and only a very long one is. Pure.
 */

import { OUTSIDE, OUTSIDE_ROW, mapContent, type Band, type Connection, type MapFilter } from "./connections";
import { type SystemPart, type SystemView } from "./system-view";
import { providesWords } from "./link-words";
import { nodeKind, type NodeKind } from "./node-kinds";
import type { SystemPageCopy } from "./page-copy";
import { PART_SHAPES } from "./part-shapes";
import { GAP_X, boxesPerRow, clearLeft, layoutMap, type LayoutBand, type MapLayout } from "./system-layout";
import { fitText, type Measure, type TextStyle } from "./text-fit";

export const NAME_STYLE: TextStyle = { size: 15, weight: 600 };
export const DETAIL_STYLE: TextStyle = { size: 12, weight: 400 };
export const TITLE_STYLE: TextStyle = { size: 10, weight: 400, mono: true, tracking: 1.2 };
export const NAME_LINE = 19;
export const DETAIL_LINE = 16;
export const TITLE_LINE = 15;
export const ICON = 20;
export const ICON_GAP = 9;

/** The widest a line of a name may get before it wraps. */
const TEXT_MAX = 210;
const NAME_LINES = 3;
const DETAIL_LINES = 3;
const BOX_MIN = { width: 150, height: 56 };
/** Above a title, under the band's rule. */
export const TITLE_TOP = 8;
/** Between a title and the boxes under it. */
const TITLE_GAP = 14;

export interface DrawnPart {
  part: SystemPart;
  kind: NodeKind;
  name: string[];
  detail: string[];
  /** The words of the second line, whole. */
  said: string;
}

export interface DrawnBand {
  key: string;
  title: string | null;
  titleLines: string[];
  /** Where the title stands, beside the lines that go past it. */
  x: number;
  y: number | null;
  parts: DrawnPart[];
  /** Parts the band's button shows or hides. */
  more: number;
  open: boolean;
  /** Set for outside systems while they are folded: their names, as text. */
  row?: NameRow;
}

export interface NameRow {
  lines: { id: string; text: string }[][];
  /** Names left out, said after the last one. */
  more: string | null;
}

export interface Drawing {
  layout: MapLayout;
  bands: DrawnBand[];
  lines: ReadonlyMap<string, Connection>;
  /** Set when parts are dots with a name: how big each dot is. */
  dots?: ReadonlyMap<string, number>;
  /** Too many lines to show them all at rest. */
  crowded?: boolean;
}

/** The second line of a box: its kind, then what it provides. Where it is stands in the panel, but for two parts of one name. */
export function boxDetail(part: SystemPart, copy: SystemPageCopy): string {
  const kind = copy.kind(part.kind);
  const what = part.run?.what;
  // What a program runs is a command line, which is for the panel.
  if (what && what !== part.name && ["data", "outside"].includes(nodeKind(part.kind).place)) return `${kind}, ${what}`;
  if (part.label !== part.name && part.repo) return `${kind}, ${part.label === `${part.repo} / ${part.name}` ? part.repo : [part.repo, part.path].filter(Boolean).join("/")}`;
  return [kind, providesWords(part, copy)].filter(Boolean).join(", ");
}

/** A part's words at `width`, and the box they need. */
function fitPart(part: SystemPart, width: number, measure: Measure, copy: SystemPageCopy) {
  const kind = nodeKind(part.kind);
  const { inset } = PART_SHAPES[kind.shape];
  const beside = inset.left + ICON + ICON_GAP + inset.right;
  const room = Math.min(TEXT_MAX, width - beside);
  const said = boxDetail(part, copy);
  const name = fitText(part.name, room, NAME_LINES, (t) => measure(t, NAME_STYLE));
  const detail = fitText(said, room, DETAIL_LINES, (t) => measure(t, DETAIL_STYLE));
  const text = Math.max(...name.lines.map((l) => measure(l, NAME_STYLE)), ...detail.lines.map((l) => measure(l, DETAIL_STYLE)));
  const drawn: DrawnPart = { part, kind, name: name.lines, detail: detail.lines, said };
  return {
    drawn,
    width: Math.ceil(beside + text) + 2,
    height: inset.top + name.lines.length * NAME_LINE + detail.lines.length * DETAIL_LINE + inset.bottom,
  };
}

/** As many names as fit, in order, and how many are left. */
function nameRow(parts: readonly SystemPart[], width: number, maxLines: number, measure: Measure, copy: SystemPageCopy): NameRow {
  const size = (t: string) => measure(t, DETAIL_STYLE);
  let best: NameRow = { lines: [], more: copy.moreNames(parts.length) };
  for (let n = 1; n <= parts.length; n++) {
    const more = n < parts.length ? copy.moreNames(parts.length - n) : null;
    const lines: NameRow["lines"] = [[]];
    let used = 0;
    const add = (text: string) => {
      if (used && used + size(text) > width) {
        lines.push([]);
        used = 0;
      }
      used += size(`${text} `);
    };
    for (const [i, { id, name }] of parts.slice(0, n).entries()) {
      const whole = fitText(name, width - 12, 1, size).lines[0]!;
      const text = i < parts.length - 1 && !(i === n - 1 && more) ? `${whole},` : whole;
      add(text);
      lines.at(-1)!.push({ id, text });
    }
    if (more) add(more);
    if (lines.length > maxLines) break;
    best = { lines, more };
  }
  return best;
}

export interface DrawOptions {
  filter: MapFilter;
  /** Pixels the drawing may take at real size. */
  room: number;
  measure: Measure;
  copy: SystemPageCopy;
  /** Folded bands the reader opened. */
  opened?: ReadonlySet<string>;
  /** Parts that must be drawn, though their band is folded. */
  keep?: ReadonlySet<string>;
  /** Outside systems to name first in their folded row. */
  first?: ReadonlySet<string>;
}

/** Beside the title of a band with a button. */
const FOLD_ROOM = 110;

/** A band as it is drawn, and what the layout needs to know of it. */
interface FittedBand {
  band: DrawnBand;
  sizes: LayoutBand;
}

type Fit = Pick<DrawOptions, "room" | "measure" | "copy" | "opened" | "keep" | "first"> & { view: SystemView; phone: boolean };

function titleOf(band: Band, { room, measure }: Fit): { titleLines: string[]; titleHeight: number } {
  if (!band.title) return { titleLines: [], titleHeight: 0 };
  const aside = band.folds || band.key === OUTSIDE ? FOLD_ROOM : 24;
  const titleLines = fitText(band.title.toUpperCase(), room - aside, 3, (t) => measure(t, TITLE_STYLE)).lines;
  return { titleLines, titleHeight: titleLines.length * TITLE_LINE + TITLE_GAP + 8 };
}

/** The outside systems folded into one row of names. */
function foldedOutside({ key, title, parts: ids }: Band, titled: ReturnType<typeof titleOf>, least: number, { view, room, measure, copy, first, phone }: Fit): FittedBand {
  const parts = ids.map((id) => view.byId.get(id)!);
  const names = (order: readonly SystemPart[], lines: number) => nameRow(order, room - 24, lines, measure, copy);
  // The usual order sets the height, so that choosing a part moves nothing.
  const height = names(parts, phone ? 4 : 2).lines.length;
  const later = (p: SystemPart) => Number(!first?.has(p.id));
  const row = names([...parts].sort((a, b) => later(a) - later(b)), height);
  return {
    band: { key, title, titleLines: titled.titleLines, x: 0, y: null, parts: [], more: row.more ? parts.length : 0, open: false, row },
    sizes: { key, titleHeight: titled.titleHeight, boxes: [{ id: OUTSIDE_ROW, width: least, height: height * NAME_LINE }] },
  };
}

/** A band of boxes of one width: all of them, or one row when it is folded. */
function boxedBand({ key, title, parts, folds }: Band, titled: ReturnType<typeof titleOf>, least: number, widest: number, { view, room, measure, copy, opened, keep }: Fit): FittedBand {
  const fitted = parts.map((id) => fitPart(view.byId.get(id)!, widest, measure, copy));
  const width = Math.max(least, ...fitted.map((f) => f.width));
  const per = boxesPerRow(width, room);
  const long = Boolean(folds) && fitted.length > per;
  const open = !long || Boolean(opened?.has(key));
  const shown = open ? fitted : fitted.filter((f, i) => i < per || keep?.has(f.drawn.part.id));
  const folded = long ? fitted.length - (open ? per : shown.length) : 0;
  return {
    band: { key, title, titleLines: titled.titleLines, x: 0, y: null, parts: shown.map((f) => f.drawn), more: key === OUTSIDE ? fitted.length : folded, open },
    sizes: { key, titleHeight: titled.titleHeight, boxes: shown.map((f) => ({ id: f.drawn.part.id, width, height: Math.max(BOX_MIN.height, f.height) })) },
  };
}

const titleWidth = (band: DrawnBand, measure: Measure) => Math.max(0, ...band.titleLines.map((l) => measure(l, TITLE_STYLE)));

/** The width the titles and the row of names need. */
function textWidth(band: DrawnBand, room: number, measure: Measure): number {
  if (band.row) return room - 24;
  return titleWidth(band, measure) + (band.more ? FOLD_ROOM : 0);
}

export function drawSystem(view: SystemView, options: DrawOptions): Drawing {
  const { filter, room, measure, copy, opened } = options;
  const outsideOpen = Boolean(opened?.has(OUTSIDE));
  const content = mapContent(view, filter, copy, outsideOpen);
  const phone = room < 520;
  // Two boxes stand side by side on a phone.
  const widest = phone ? Math.max(BOX_MIN.width, Math.floor((room - GAP_X - 24) / 2)) : room;
  const least = Math.min(BOX_MIN.width, widest);
  const fit: Fit = { ...options, view, phone };
  const bands = content.bands.map((band) => {
    const titled = titleOf(band, fit);
    return band.key === OUTSIDE && !outsideOpen ? foldedOutside(band, titled, least, fit) : boxedBand(band, titled, least, widest, fit);
  });
  const layout = layoutMap(
    bands.map((b) => b.sizes),
    content.lines.map((l) => ({ id: l.id, from: l.from, to: l.to, arrows: l.arrows, group: l.role })),
    room,
    Math.min(room - 24, Math.max(0, ...bands.map(({ band }) => textWidth(band, room, measure)))),
  );
  const tops = new Map(layout.titles.map((t) => [t.key, t.y]));
  const byId = new Map(content.lines.map((l) => [l.id, l]));
  const always = layout.lines.filter((l) => !byId.get(l.id)!.quiet);
  const placed = bands.map(({ band }): DrawnBand => {
    const y = tops.get(band.key);
    if (y === undefined) return band;
    const title = { x: 0, y, width: titleWidth(band, measure), height: TITLE_TOP + band.titleLines.length * TITLE_LINE };
    return { ...band, x: clearLeft(always, title, layout.width - (band.more ? FOLD_ROOM : 0)), y };
  });
  return { layout, bands: placed, lines: byId };
}
