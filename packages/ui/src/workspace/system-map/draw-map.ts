/**
 * The drawing as data: each part's words fitted to its outline, every band
 * as wide as its longest name needs, and the layout of it all. A name wraps
 * before it is shortened, and only a very long one is. Pure.
 */

import { OUTSIDE, OUTSIDE_ROW, mapContent, type Connection, type MapFilter } from "./connections";
import { folderBeside, linksInside, type SystemPart, type SystemView } from "./system-view";
import { providesWords } from "./link-words";
import { nodeKind, type NodeKind } from "./node-kinds";
import type { SystemPageCopy } from "./page-copy";
import { PART_SHAPES } from "./part-shapes";
import { GAP_X, boxesPerRow, clearLeft, layoutMap, type MapLayout } from "./system-layout";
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
const DETAIL_LINES = 2;
const BOX_MIN = { width: 150, height: 56 };
/** Above a title, under the band's rule. */
export const TITLE_TOP = 8;
/** Between a title and the boxes under it. */
const TITLE_GAP = 14;

/** Past this many linked parts, or lines, a drawing is a tangle and the page lists systems instead. */
export const DRAWN_PARTS = 80;
export const DRAWN_LINES = 200;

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
  /** Parts left out until the band is opened. */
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
}

/** The second line of a box: what it is, or where it is, without saying its name again. */
export function boxDetail(part: SystemPart, copy: SystemPageCopy): string {
  const kind = copy.kind(part.kind);
  const what = part.run?.what;
  // What a program runs is a command line, which is for the panel.
  if (what && what !== part.name && ["data", "outside"].includes(nodeKind(part.kind).place)) return `${kind}, ${what}`;
  const folder = folderBeside(part);
  const provides = providesWords(part, copy);
  // Two parts of one name are told apart by the repository.
  const repo = part.label !== part.name && part.repo ? `${part.repo}/` : "";
  if (folder) return `${repo}${folder}`;
  const parent = part.path?.split("/").slice(0, -1).join("/");
  if (repo) return repo + (parent || part.path);
  if (provides) return `${kind}, ${provides}`;
  return parent || kind;
}

/** Whether the whole system is small enough to draw. */
export function isDrawable(view: SystemView): boolean {
  const links = linksInside(view);
  return new Set(links.flatMap((l) => [l.user, l.provider])).size <= DRAWN_PARTS && links.length <= DRAWN_LINES;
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
  /** Repositories with files that could not be read. */
  unread?: { has(repo: string): boolean };
}

export function drawSystem(view: SystemView, { filter, room, measure, copy, opened, keep, first, unread }: DrawOptions): Drawing {
  const outsideOpen = Boolean(opened?.has(OUTSIDE));
  const content = mapContent(view, filter, copy, outsideOpen, unread);
  // Two boxes stand side by side on a phone.
  const phone = room < 520;
  const widest = phone ? Math.max(BOX_MIN.width, Math.floor((room - GAP_X - 24) / 2)) : room;
  const least = Math.min(BOX_MIN.width, widest);
  const bands = content.bands.map((band) => {
    const titleLines = band.title ? fitText(band.title.toUpperCase(), room - (band.folds || band.key === OUTSIDE ? 110 : 24), 3, (t) => measure(t, TITLE_STYLE)).lines : [];
    const titleHeight = titleLines.length ? titleLines.length * TITLE_LINE + TITLE_GAP + 8 : 0;
    if (band.key === OUTSIDE && !outsideOpen) {
      const parts = band.parts.map((id) => view.byId.get(id)!);
      const names = (order: readonly SystemPart[], lines: number) => nameRow(order, room - 24, lines, measure, copy);
      // The usual order sets the height, so that choosing a part moves nothing.
      const height = names(parts, phone ? 4 : 2).lines.length;
      const row = names([...parts].sort((a, b) => Number(first?.has(b.id) ?? false) - Number(first?.has(a.id) ?? false)), height);
      return {
        band: { key: band.key, title: band.title, titleLines, x: 0, y: null, parts: [], more: parts.length, open: false, row } satisfies DrawnBand,
        sizes: { key: band.key, titleHeight, boxes: [{ id: OUTSIDE_ROW, width: least, height: height * NAME_LINE }] },
      };
    }
    const fitted = band.parts.map((id) => fitPart(view.byId.get(id)!, widest, measure, copy));
    const width = Math.max(least, ...fitted.map((f) => f.width));
    const per = boxesPerRow(width, room);
    const folds = band.folds && fitted.length > per;
    const open = !folds || Boolean(opened?.has(band.key));
    const shown = open ? fitted : fitted.filter((f, i) => i < per || keep?.has(f.drawn.part.id));
    return {
      band: { key: band.key, title: band.title, titleLines, x: 0, y: null, parts: shown.map((f) => f.drawn), more: band.key === OUTSIDE ? fitted.length : folds ? fitted.length - per : 0, open } satisfies DrawnBand,
      sizes: {
        key: band.key,
        titleHeight,
        boxes: shown.map((f) => ({ id: f.drawn.part.id, width, height: Math.max(BOX_MIN.height, f.height) })),
      },
    };
  });
  const layout = layoutMap(
    bands.map((b) => b.sizes),
    content.lines.map((l) => ({ id: l.id, from: l.from, to: l.to, arrows: l.arrows, group: l.role })),
    room,
    Math.min(room - 24, Math.max(0, ...bands.map(({ band }) => (band.row ? room - 24 : Math.max(0, ...band.titleLines.map((l) => measure(l, TITLE_STYLE))) + (band.more ? 110 : 0))))),
  );
  const tops = new Map(layout.titles.map((t) => [t.key, t.y]));
  const byId = new Map(content.lines.map((l) => [l.id, l]));
  const always = layout.lines.filter((l) => !byId.get(l.id)!.quiet);
  const placed = bands.map(({ band }): DrawnBand => {
    const y = tops.get(band.key);
    if (y === undefined) return band;
    const width = Math.max(...band.titleLines.map((l) => measure(l, TITLE_STYLE)));
    const x = clearLeft(always, { x: 0, y, width, height: TITLE_TOP + band.titleLines.length * TITLE_LINE }, layout.width - (band.more ? 110 : 0));
    return { ...band, x, y };
  });
  return { layout, bands: placed, lines: byId };
}
