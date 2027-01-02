/**
 * What the map can draw and what it shows: one connection per pair of parts
 * and kind of link, the filters over both, and the bands the parts stand in.
 * A band's title must hold for the links shown, so it is chosen here from the
 * parts in it. Pure, no React.
 */

import { nodeKind } from "./node-kinds";
import type { SystemPageCopy } from "./page-copy";
import { LINK_ROLES, RUN_ROLES, isOutside, linkCount, linksInside, type LinkRole, type SystemLink, type SystemPart, type SystemView } from "./system-view";

/** One line: every link of one role between two parts, whichever way each goes. */
export interface Connection {
  id: string;
  role: LinkRole;
  from: string;
  to: string;
  arrows: SystemLink["arrows"];
  links: SystemLink[];
  /** Drawn only for the chosen part: it goes to the folded row of outside systems. */
  quiet?: boolean;
}

export function connectionsOf(links: readonly SystemLink[]): Connection[] {
  const out = new Map<string, Connection>();
  for (const link of links) {
    const { from, to, role, arrows } = link;
    const id = `${[from, to].sort().join("\u0000")}\u0000${role}`;
    const line = out.get(id);
    if (!line) {
      out.set(id, { id, role, from, to, arrows, links: [link] });
      continue;
    }
    line.links.push(link);
    if (line.arrows === "none") Object.assign(line, { from, to, arrows });
    else if (arrows === "both" || (arrows === "to" && line.from !== from)) line.arrows = "both";
  }
  return [...out.values()];
}

const isDeclared = (l: SystemLink) => l.facts.every((f) => f.declared);

/** How much it carries, one way and the other. */
export function connectionCounts({ from, links }: Connection): { there: number; back: number } {
  let [there, back] = [0, 0];
  // A package that is declared and seen in use is one link, not two.
  for (const l of links) {
    if (isDeclared(l) && links.some((o) => o.from === l.from && !isDeclared(o))) continue;
    if (l.from === from) there += linkCount(l);
    else back += linkCount(l);
  }
  return { there, back };
}

/** A line is only likely when every link behind it is. */
export function isLikely(line: Connection): boolean {
  return line.links.every((l) => l.facts.every((f) => f.likely));
}

// ---------------------------------------------------------------------------
// Filters.
// ---------------------------------------------------------------------------

export interface MapFilter {
  /** Words of the kinds left out. Two kinds with one word are one filter. */
  hidden: ReadonlySet<string>;
  roles: ReadonlySet<LinkRole>;
}

/** Past this many linked parts, or lines, a drawing of boxes is a tangle. */
const DRAWN_PARTS = 80;
export const DRAWN_LINES = 200;

/** Whether the lines of one kind can be drawn at all. */
export const fitsMap = (links: readonly SystemLink[], role: LinkRole) => connectionsOf(links.filter((l) => l.role === role)).length <= DRAWN_LINES;

/** Whether what the map starts with is small enough for boxes; else each part is a dot with its name. */
export function isDrawable(view: SystemView): boolean {
  const { roles } = startingFilter(view);
  const lines = connectionsOf([...linksInside(view), ...view.others.filter((l) => roles.has(l.role))]);
  return new Set(lines.flatMap((l) => [l.from, l.to])).size <= DRAWN_PARTS && lines.length <= DRAWN_LINES;
}

/** What the reader changed on the filter in view, put on the one kept: a trace shows more than was chosen. */
export function changeFilter(kept: MapFilter, shown: MapFilter, next: MapFilter): MapFilter {
  const apply = <T>(k: ReadonlySet<T>, s: ReadonlySet<T>, n: ReadonlySet<T>) => new Set([...[...k].filter((x) => n.has(x) || !s.has(x)), ...[...n].filter((x) => !s.has(x))]);
  return { hidden: apply(kept.hidden, shown.hidden, next.hidden), roles: apply(kept.roles, shown.roles, next.roles) };
}

/** Everything found at run time; what is linked by packages alone would show no line at all, so it starts with those. */
export function startingFilter(view: SystemView): MapFilter {
  return { hidden: new Set(), roles: new Set(linksInside(view).length ? RUN_ROLES : [...RUN_ROLES, "packages"]) };
}

export interface FilterOptions {
  kinds: { word: string; kind: string; count: number }[];
  roles: { role: LinkRole; count: number }[];
}

/** `every`: also the kinds with too many lines for a map of boxes. */
export function filterOptions(view: SystemView, copy: SystemPageCopy, every = false): FilterOptions {
  const kinds = new Map<string, FilterOptions["kinds"][number]>();
  for (const p of placed(view)) {
    const word = copy.kind(p.kind);
    const row = kinds.get(word) ?? { word, kind: p.kind, count: 0 };
    row.count += 1;
    kinds.set(word, row);
  }
  const lines = connectionsOf([...linksInside(view), ...view.others]);
  const roles = LINK_ROLES.map((role) => ({ role, count: lines.filter((l) => l.role === role).length }));
  // What joins too many parts to draw is only listed, part by part.
  return { kinds: [...kinds.values()].sort((a, b) => b.count - a.count), roles: roles.filter((r) => r.count > 0 && (every || RUN_ROLES.includes(r.role) || fitsMap(view.others, r.role))) };
}

/** The parts the map draws. An image that matched no code is named in the note instead. */
const placed = (view: SystemView) => view.parts.filter((p) => p.kind !== "unplaced");

/** What the page's header counts: the parts here and the run-time connections between them. */
export function countView(view: SystemView): { parts: number; repos: number; connections: number } {
  const parts = placed(view).filter((p) => !isOutside(p));
  return { parts: parts.length, repos: new Set(parts.flatMap((p) => p.repo ?? [])).size, connections: connectionsOf(linksInside(view)).length };
}

// ---------------------------------------------------------------------------
// Bands.
// ---------------------------------------------------------------------------

export interface Band {
  key: string;
  /** Null for a band that goes on from the one above. */
  title: string | null;
  parts: string[];
  /** The band may be long and says little: it starts folded. */
  folds: boolean;
}

/** The band of outside systems, and the place its lines go to while it is a row of names. */
export const OUTSIDE = "outside";
export const OUTSIDE_ROW = "outside:row";

/** Shared code that is shown unfolded. */
const SHARED_SHOWN = 24;

export interface MapContent {
  /** The outside systems are the band `OUTSIDE`, most called first. */
  bands: Band[];
  lines: Connection[];
}

/**
 * How far each program is from the front: one step past the furthest that
 * calls it, with the links that close a loop left out. A reader of a topic
 * comes after whoever sends to it.
 */
function ranksOf(parts: readonly SystemPart[], lines: readonly Connection[]): Map<string, number> {
  const ids = parts.map((p) => p.id);
  const fronts = parts.filter((p) => nodeKind(p.kind).front).map((p) => p.id);
  const out = new Map<string, Set<string>>();
  const into = new Set<string>();
  const at = new Set(ids);
  const join = (a: string, b: string) => {
    if (a === b || !at.has(a) || !at.has(b)) return;
    out.set(a, (out.get(a) ?? new Set()).add(b));
    into.add(b);
  };
  const senders = new Map<string, string[]>();
  for (const l of lines) if (l.role === "messages" && !at.has(l.to)) senders.set(l.to, [...(senders.get(l.to) ?? []), l.from]);
  for (const l of lines) {
    if (l.arrows === "none" && !RUN_ROLES.includes(l.role)) continue;
    if (l.arrows === "both") {
      // The way with more links is the way it runs; the other closes the loop.
      const { there, back } = connectionCounts(l);
      if (there >= back) join(l.from, l.to);
      else join(l.to, l.from);
    } else join(l.from, l.to);
    if (l.role === "messages") for (const sender of senders.get(l.from) ?? []) join(sender, l.to);
  }
  const state = new Map<string, "open" | "done">();
  const before = new Map<string, string[]>();
  const visit = (id: string) => {
    state.set(id, "open");
    for (const next of out.get(id) ?? []) {
      if (state.get(next) === "open") continue;
      before.set(next, [...(before.get(next) ?? []), id]);
      if (!state.has(next)) visit(next);
    }
    state.set(id, "done");
  };
  // A loop is cut where it leads back to a front.
  for (const id of [...ids.filter((i) => !into.has(i)), ...fronts, ...ids]) if (!state.has(id)) visit(id);
  const rank = new Map<string, number>();
  const place = (id: string): number => {
    const known = rank.get(id);
    if (known !== undefined) return known;
    const r = Math.max(-1, ...(before.get(id) ?? []).map(place)) + 1;
    rank.set(id, r);
    return r;
  };
  ids.forEach(place);
  return rank;
}

function programBands(parts: readonly SystemPart[], lines: readonly Connection[], view: SystemView, copy: SystemPageCopy): Band[] {
  const rank = ranksOf(parts, lines);
  const called = new Set(view.links.filter((l) => l.role === "calls").map((l) => l.provider));
  const rows: SystemPart[][] = [];
  for (const p of parts) (rows[rank.get(p.id)!] ??= []).push(p);
  const plain = (row: SystemPart[]) => (row.some((p) => nodeKind(p.kind).place === "code") ? copy.bandServicesAndCode : copy.bandServices);
  const firstTitle = (row: SystemPart[]): string | null => {
    if (row.some((p) => nodeKind(p.kind).front)) return copy.bandFront;
    // One of them is called: a filter hides the caller, or the calls go round in a loop.
    return row.some((p) => called.has(p.id)) ? null : copy.bandNoCaller;
  };
  const first = rows[0] ? firstTitle(rows[0]) : null;
  return rows.map((row, i) => ({
    key: `rank${i}`,
    title: i === 0 ? (first ?? plain(row)) : i === 1 && first ? plain(row) : null,
    parts: row.map((p) => p.id),
    folds: false,
  }));
}

/** One line from each part to the row its outside systems are folded into. */
function toRow(lines: readonly Connection[], outside: ReadonlySet<string>): Connection[] {
  const out = new Map<string, Connection>();
  for (const { from, to, links } of lines) {
    const user = outside.has(from) ? to : from;
    const line = out.get(user) ?? { id: `${user}\u0000${OUTSIDE_ROW}`, role: "calls", from: user, to: OUTSIDE_ROW, arrows: "to", links: [], quiet: true };
    line.links.push(...links);
    out.set(user, line);
  }
  return [...out.values()];
}

/** The parts and lines a filter leaves, in bands from the front to the data, then what the lines shown do not reach. */
export function mapContent(view: SystemView, filter: MapFilter, copy: SystemPageCopy, outsideOpen = false): MapContent {
  const parts = placed(view).filter((p) => !filter.hidden.has(copy.kind(p.kind)));
  const here = new Set(parts.map((p) => p.id));
  const every = [...view.links, ...view.others];
  const lines = connectionsOf(every.filter((l) => filter.roles.has(l.role) && here.has(l.user) && here.has(l.provider)));
  const linked = new Set(lines.flatMap((l) => [l.from, l.to]));
  const calls = new Map<string, number>();
  for (const l of lines) for (const id of [l.from, l.to]) calls.set(id, (calls.get(id) ?? 0) + l.links.reduce((n, k) => n + linkCount(k), 0));
  const outside = parts.filter(isOutside).sort((a, b) => (calls.get(b.id) ?? 0) - (calls.get(a.id) ?? 0));
  const beyond = new Set(outside.map((p) => p.id));
  const far = lines.filter((l) => beyond.has(l.from) || beyond.has(l.to));

  // Links that exist and are not shown, so that no title calls their ends unconnected.
  const unseen = new Map<string, Set<LinkRole>>();
  for (const l of every) for (const id of [l.user, l.provider]) unseen.set(id, (unseen.get(id) ?? new Set()).add(l.role));
  const rolesOf = (row: readonly SystemPart[]) =>
    LINK_ROLES.filter((r) => !filter.roles.has(r) && row.some((p) => unseen.get(p.id)?.has(r))).map((r) => copy.linkedBy(r));

  const on = parts.filter((p) => linked.has(p.id));
  const place = (p: SystemPart) => nodeKind(p.kind).place;
  const off = parts.filter((p) => !linked.has(p.id) && !beyond.has(p.id));
  const hidden = off.filter((p) => unseen.has(p.id));
  const shared = hidden.filter((p) => place(p) === "code");
  const others = hidden.filter((p) => place(p) !== "code");
  const loose = off.filter((p) => !unseen.has(p.id));

  const band = (key: string, row: readonly SystemPart[], title: string, folds = false): Band[] =>
    row.length ? [{ key, title, parts: row.map((p) => p.id), folds }] : [];
  return {
    lines: outsideOpen ? lines : [...lines.filter((l) => !far.includes(l)), ...toRow(far, beyond)],
    bands: [
      ...programBands(on.filter((p) => place(p) === "program" || place(p) === "code"), lines, view, copy),
      ...band("data", on.filter((p) => place(p) === "data"), copy.colData),
      ...band(OUTSIDE, outside, copy.bandOutside(outside.length)),
      ...band("shared", shared, copy.bandShared(shared.length, rolesOf(shared)), shared.length > SHARED_SHOWN),
      ...band("hidden", others, copy.bandHidden(others.length, rolesOf(others)), true),
      ...band("loose", loose, copy.bandLoose(loose.length), true),
    ],
  };
}
