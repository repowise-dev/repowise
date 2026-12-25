/**
 * The change briefing as data and words, shared by every host of the
 * "What changed" card.
 *
 * Words go through one `BriefingText` function, so a host passes its own
 * translator; `briefingEnglish` is the default. Counts that decide a plural
 * are passed as numbers, every other figure already formatted.
 */
import type { ChangeBriefingResponse } from "@repowise-dev/types/changes";
import { formatNumber } from "../lib/format";

/** One change as a story or a component lists it. */
export interface BriefingChangeRef {
  id: string;
  title?: string | null;
  headline?: string | null;
  ref?: string | null;
}

/** Changes that belong together. A server that found none sends no stories. */
export interface BriefingStory {
  title: string;
  /** One line of evidence for why these changes are one story. */
  why?: string | null;
  change_count: number;
  /** The first of the story's changes; `change_count` is the total. */
  changes: BriefingChangeRef[];
  components?: string[];
  paths?: string[];
}

/** Possible breaks counted per component, over the whole total and not only the listed rows. */
export interface BriefingBreakGroup {
  component: string;
  title?: string | null;
  count: number;
}

/** The briefing with the fields newer servers add. */
export type Briefing = ChangeBriefingResponse & {
  stories?: BriefingStory[] | null | undefined;
  might_break_groups?: BriefingBreakGroup[] | null;
};

export interface BreakRow {
  change_id?: string;
  component?: string | null;
  symbol?: string;
  symbol_id?: string | null;
  qualified?: string | null;
  path?: string;
  change?: string;
  effect?: string | null;
  reason?: string | null;
  ref?: string | null;
  certainty?: "measured" | "uncertain" | null;
}

type Values = Record<string, string | number>;
const plural = (v: Values, one: string, other: string) => `${formatNumber(Number(v.count))} ${v.count === 1 ? one : other}`;
const NOT_COUNTED = "(version changes and references to folders in this repository are not counted)";
const NOT_COUNTED_NONE = "(dependency version changes and references to folders in this repository are not counted)";

const ENGLISH = {
  mainChanges: () => "Main changes",
  changeSize: (v) => `${plural(v, "production line", "production lines")} in ${v.name}`,
  measuredFacts: () => "Measured facts",
  storyChanges: (v) => plural(v, "change", "changes"),
  storyFiles: () => "Mostly in",
  listedOf: (v) => `${v.shown} of ${v.total} listed here.`,
  seeAllChanges: () => "See all changes",
  explore: () => "Explore by component",
  exploreHint: (v) => `${v.shown} of ${v.total} components, most changed first`,
  onMap: (v) => `Show ${v.name} on the knowledge graph`,
  onTheMap: () => "Show on the map",
  wiki: () => "documentation",
  mightBreakTitle: () => "Might break for you",
  mightBreakNone: () => "Nothing measured removes or breaks a public declaration.",
  breakCount: (v) => `${plural(v, "possible interface change", "possible interface changes")}.`,
  breakCountSoFar: (v) => `${plural(v, "possible interface change", "possible interface changes")} found so far.`,
  outsideComponents: () => "Outside any component",
  breakGroupOther: () => "Not confirmed, or in other components",
  breakMoreGroups: (v) => `Show ${v.count} more`,
  coverageChecked: (v) => `Checked ${v.checked} of ${v.eligible} changes for interface breaks.`,
  coverageCheckedPartial: (v) =>
    `Checked ${v.checked} of ${v.eligible} changes for interface breaks, ${v.partial} of them only in part.`,
  coverageOutside: (v) => `Not listed: ${plural(v, "break", "breaks")} made by commits outside this window's changes.`,
  noneFound: () => "None found in the changes checked.",
  noneFoundChecked: (v) => `None found in the ${v.checked} checked.`,
  notCheckedYet: () => "Not checked yet. The changes are still being read.",
  notChecked: () => "No change was checked for interface breaks.",
  notCheckedWhy: (v) => `No change was checked for interface breaks: ${v.reason}.`,
  mightBreakRemovedFrom: () => "removed from",
  mightBreakChangedIn: () => "changed incompatibly in",
  mightBreakSignatureIn: () => "signature changed in",
  uncertain: () => "not confirmed",
  uncertainHint: () => "The comparison could not confirm that this breaks callers.",
  summaryBreaks: (v) => plural(v, "possible break", "possible breaks"),
  summaryBreaksSoFar: (v) => `${plural(v, "possible break", "possible breaks")} so far`,
  summaryNoBreaks: () => "no interface breaks",
  summaryNotCheckedYet: () => "breaks not checked yet",
  summaryNotChecked: () => "breaks not checked",
  summaryNoneFound: () => "no breaks found in the changes checked",
  shapeTitle: () => "Shape of the code",
  shapeAdded: (v) => plural(v, "file added", "files added"),
  shapeRemoved: (v) => plural(v, "file removed", "files removed"),
  shapeRenamed: (v) => plural(v, "file renamed", "files renamed"),
  shapeDependencies: (v) => `${v.shown} ${v.count === 1 ? "dependency" : "dependencies"} added or removed ${NOT_COUNTED}`,
  shapeDependenciesUnread: () => "dependencies not measured",
  shapeDependenciesUnreadIn: (v) => `dependencies not measured in ${v.count} of the ${v.read} changes read`,
  shapeLinksUnread: () => "connections involving the files added not measured",
  shapeLinksUnreadIn: (v) => `connections involving the files added not measured in ${v.count} of the ${v.read} changes read`,
  shapeNotMeasuredIn: (v) => `(not measured in ${v.count} of the ${v.read} read)`,
  shapeScope: (v) => `In the ${v.read} of ${v.total} changes read for structure:`,
  shapeNoneScoped: (v) =>
    `No structural change measured in the ${v.read} of ${v.total} changes read for structure ${NOT_COUNTED_NONE}.`,
  shapeNoneRead: (v) => `The structure of none of the ${v.total} changes was read.`,
  shapeLinks: (v) =>
    plural(
      v,
      "current connection between components that involves the files added",
      "current connections between components that involve the files added",
    ),
  shapeNone: () => `No structural change measured ${NOT_COUNTED_NONE}.`,
  shapeReading: () => "Still being read.",
  "signals.lines": (v) => plural(v, "production line", "production lines"),
  "signals.changes": (v) => plural(v, "change", "changes"),
  "signals.visible": (v) => `${v.count} user-facing`,
  "signals.files_added": (v) => plural(v, "file added", "files added"),
  "signals.links": (v) => plural(v, "current connection involving added files", "current connections involving added files"),
  "signals.dependencies": (v) => plural(v, "dependency change", "dependency changes"),
  "signals.breaking": (v) => plural(v, "removed or changed public declaration", "removed or changed public declarations"),
  shortVersion: () => "The short version",
  readMore: () => "Read the full briefing",
  sectionThemes: (v) => plural(v, "theme", "themes"),
  sectionItems: (v) => plural(v, "item", "items"),
  gistMore: (v) => `(+${v.count} more)`,
  sectionsNav: () => "Briefing sections",
  closeBriefing: () => "Close the briefing",
  readInWiki: () => "Read in the documentation:",
  writtenByModel: () => "Written by the repository's model from the measured changes. Each reference opens its change.",
} satisfies Record<string, (v: Values) => string>;

export type BriefingTextKey = keyof typeof ENGLISH;
export type BriefingText = (key: BriefingTextKey, values?: Values) => string;

export const BRIEFING_TEXT_KEYS = Object.keys(ENGLISH) as BriefingTextKey[];

export const briefingEnglish: BriefingText = (key, values = {}) => (ENGLISH[key] as (v: Values) => string)(values);

// ── Changes ─────────────────────────────────────────────────────────────────

/** Only the conventional-commit types: "Python: drop 3.8" keeps its first word. */
const CONVENTIONAL_PREFIX = /^(feat|fix|chore|docs|refactor|perf|test|build|ci|style|revert)(\([^)]*\))?!?:\s+/i;

/**
 * A conventional-commit prefix (`feat(report): `) is the author's filing, not
 * the reader's news. What follows starts the line, so a plain first word gets
 * its capital; a name (`useCache`, `max_size`) stays as written.
 */
export function displayTitle(title: string): string {
  const rest = title.replace(CONVENTIONAL_PREFIX, "");
  return rest === title ? title : rest.replace(/^[a-z]+(?=\s|$)/, (word) => word[0]!.toUpperCase() + word.slice(1));
}

/** The server's name for code no component holds (`ranking.OUTSIDE`): said in words, never as a component. */
const OUTSIDE = "(outside components)";

export function componentName(theme: { component: string; title?: string | null }, text: BriefingText): string {
  return theme.component === OUTSIDE ? text("outsideComponents") : theme.title || theme.component;
}

/** What a change is called: the headline when a model wrote one, else its title. */
export function changeTitle(change: BriefingChangeRef): string {
  return change.headline || displayTitle(change.title ?? "");
}

/** A cited change as the reader's forge writes it: the server's stored ref, or null. */
export function refFor(b: Briefing, id: string): string | null {
  return b.refs?.[id] ?? null;
}

export interface TopChange {
  change: BriefingChangeRef;
  theme: Briefing["themes"][number];
  /** Production lines the change touched in that component; 0 when not known. */
  lines: number;
}

/** A change id in words that claim no forge: `pr-12` is "PR 12", a commit or merge its short sha. */
export function neutralRef(id: string): string {
  const at = id.indexOf("-");
  const [kind, value] = [id.slice(0, at), id.slice(at + 1)];
  if (kind === "commit" || kind === "merge") return value.slice(0, 7);
  if (kind === "pr" || kind === "cl") return `${kind.toUpperCase()} ${value.split("-")[0]}`;
  return kind === "change" ? value.slice(0, 9) : id;
}

/** The largest of the changes the components list, once each, by the production lines in the component they changed most. */
export function topChanges(b: Briefing, limit: number): TopChange[] {
  const largest = new Map<string, TopChange>();
  for (const theme of b.themes) {
    for (const change of theme.changes) {
      const lines = change.production_lines ?? 0;
      const known = largest.get(change.id);
      if (!known || lines > known.lines) largest.set(change.id, { change, theme, lines });
    }
  }
  return [...largest.values()].sort((x, y) => y.lines - x.lines).slice(0, limit);
}

/** The signal counts a component lists, in the order the server weighs them. */
const SIGNALS = ["lines", "changes", "visible", "files_added", "links", "dependencies", "breaking"] as const;

/** A component's counts in words, largest signal first, empty ones left out. */
export function signalsText(signals: Record<string, number>, text: BriefingText): string {
  return SIGNALS.filter((k) => (signals[k] ?? 0) > 0)
    .map((k) => text(`signals.${k}`, { count: signals[k] ?? 0 }))
    .join(", ");
}

// ── Might break ─────────────────────────────────────────────────────────────

/**
 * How many changes the interface comparison read, of the ones it could, or
 * null from a server that does not say (reading a change's structure is not
 * the same as comparing its interface, so it is not counted as checked).
 */
export function apiCoverage(
  b: Briefing,
): { checked: number; eligible: number; partial: number; complete: boolean } | null {
  const c = b.coverage;
  if (c.api_checked == null || c.api_eligible == null) return null;
  const partial = c.api_partial ?? 0;
  return {
    checked: c.api_checked,
    eligible: c.api_eligible,
    partial,
    complete: c.complete ?? (c.api_checked >= c.api_eligible && partial === 0),
  };
}

/** "Checked N of M changes for interface breaks.", or empty when the server does not say. */
export function coverageLine(b: Briefing, text: BriefingText): string {
  const cov = apiCoverage(b);
  if (!cov) return "";
  const figures = { checked: formatNumber(cov.checked), eligible: formatNumber(cov.eligible) };
  const line =
    cov.partial > 0
      ? text("coverageCheckedPartial", { ...figures, partial: formatNumber(cov.partial) })
      : text("coverageChecked", figures);
  const outside = b.coverage.api_outside ?? 0;
  return outside > 0 ? `${line} ${text("coverageOutside", { count: outside })}` : line;
}

export function breakTotal(b: Briefing): number {
  return b.might_break_total ?? b.might_break.length;
}

/** What an empty might-break list may honestly say: "nothing" only when every change was checked. */
export function noBreaksText(b: Briefing, text: BriefingText): string {
  const cov = apiCoverage(b);
  if (!cov) return text("noneFound");
  // Nothing compared yet is not "none found": say it is not checked, and why.
  if (cov.checked === 0 && !cov.complete) {
    if (b.coverage.structure_pending > 0) return text("notCheckedYet");
    const reason = b.coverage.api_reason;
    return reason ? text("notCheckedWhy", { reason }) : text("notChecked");
  }
  return cov.complete ? text("mightBreakNone") : text("noneFoundChecked", { checked: formatNumber(cov.checked) });
}

/** The possible breaks in one line: how many, said as provisional until every change was checked, and how much was. */
export function breaksLine(b: Briefing, text: BriefingText): string {
  const total = breakTotal(b);
  // "Not checked" already says none of them were.
  if (total === 0 && apiCoverage(b)?.checked === 0 && !apiCoverage(b)?.complete) return noBreaksText(b, text);
  const count =
    total === 0
      ? noBreaksText(b, text)
      : text(apiCoverage(b)?.complete === false ? "breakCountSoFar" : "breakCount", { count: total });
  return [count, coverageLine(b, text)].filter(Boolean).join(" ");
}

/** The window line's break count: never "none" unless every change was checked. */
export function breaksSummary(b: Briefing, text: BriefingText): string {
  const total = breakTotal(b);
  const cov = apiCoverage(b);
  if (total > 0) return text(cov?.complete === false ? "summaryBreaksSoFar" : "summaryBreaks", { count: total });
  if (cov && cov.checked === 0 && !cov.complete) {
    return text(b.coverage.structure_pending > 0 ? "summaryNotCheckedYet" : "summaryNotChecked");
  }
  return text(cov?.complete ? "summaryNoBreaks" : "summaryNoneFound");
}

/**
 * A row's certainty: the server's, else the contract's rule for rows stored
 * before it was written (a removal or a breaking signature is measured; any
 * other signature change is not confirmed).
 */
export function certaintyOf(row: BreakRow): "measured" | "uncertain" {
  return row.certainty ?? (row.change === "removed" || row.effect === "breaking" ? "measured" : "uncertain");
}

/** `Class.method` for a row: the server's `qualified`, else the local part of its `symbol_id`, else the bare name. */
export function qualifiedName(row: BreakRow): string {
  if (row.qualified) return row.qualified;
  const parts = row.symbol_id?.split("::") ?? [];
  return parts.length > 1 ? parts.slice(1).join(".") : (row.symbol ?? "");
}

/** What happened to the interface: removed, changed incompatibly, or (not confirmed) its signature changed. */
export function breakVerb(row: BreakRow, text: BriefingText): string {
  if (row.change === "removed") return text("mightBreakRemovedFrom");
  return text(certaintyOf(row) === "uncertain" ? "mightBreakSignatureIn" : "mightBreakChangedIn");
}

export interface BreakGroup {
  /** The component's id and name, or null for the breaks no count places in one. */
  component: string | null;
  name: string | null;
  count: number;
  rows: BreakRow[];
}

const measuredFirst = (rows: BreakRow[]) => [
  ...rows.filter((row) => certaintyOf(row) === "measured"),
  ...rows.filter((row) => certaintyOf(row) !== "measured"),
];

/** Breaks counted per component, and which rows those counts include. */
interface BreakCounts {
  counts: Map<string, number>;
  counted: (row: BreakRow) => boolean;
}

/** The server's groups, else the best an older server says. */
function breakCounts(b: Briefing, rows: BreakRow[]): BreakCounts {
  const every = () => true;
  if (b.might_break_groups?.length) {
    return { counts: new Map(b.might_break_groups.map((g) => [g.component, g.count])), counted: every };
  }
  // Every row is here, so counting them is exact.
  if (rows.length >= breakTotal(b)) {
    const counts = new Map<string, number>();
    for (const { component } of rows) if (component) counts.set(component, (counts.get(component) ?? 0) + 1);
    return { counts, counted: every };
  }
  // A component's `breaking` signal counts its measured breaks only.
  const breaking = b.themes.filter((t) => (t.signals.breaking ?? 0) > 0);
  return {
    counts: new Map(breaking.map((t) => [t.component, t.signals.breaking!])),
    counted: (row) => certaintyOf(row) === "measured",
  };
}

/**
 * The possible breaks per component, most first, counted over the total and
 * never by the length of the capped list. What no count places comes last,
 * unnamed.
 */
export function breakGroups(b: Briefing): BreakGroup[] {
  const rows = b.might_break as BreakRow[];
  const { counts, counted } = breakCounts(b, rows);
  counts.delete(OUTSIDE);
  const titles = new Map([...b.themes, ...(b.might_break_groups ?? [])].map((c) => [c.component, c.title]));
  const placed = (row: BreakRow) => !!row.component && counts.has(row.component) && counted(row);
  const groups: BreakGroup[] = [...counts]
    .sort((x, y) => y[1] - x[1])
    .map(([component, count]) => ({
      component,
      name: titles.get(component) || component,
      count,
      rows: measuredFirst(rows.filter((row) => row.component === component && placed(row))),
    }));
  const others = measuredFirst(rows.filter((row) => !placed(row)));
  const rest = Math.max(breakTotal(b) - groups.reduce((sum, g) => sum + g.count, 0), others.length);
  if (rest > 0) groups.push({ component: null, name: null, count: rest, rows: others });
  return groups;
}

// ── Shape ───────────────────────────────────────────────────────────────────

/** Rows the server lists before it caps (`FACT_ROWS`); a list this long may hold more. */
const FACT_ROWS = 20;

/** Changes whose structure is still to read: the pending compare of the window's two ends is none. */
export function changesPending(b: Briefing): number {
  return b.coverage.structure_pending - (b.coverage.api_pending ? 1 : 0);
}

/** A fact with the read changes that could not measure it: "not measured", never none. */
function withUnread(
  text: BriefingText,
  measured: string | null,
  unread: number,
  read: number | undefined,
  keys: { all: BriefingTextKey; some: BriefingTextKey },
): string | null {
  if (!unread) return measured;
  const figures = { count: formatNumber(unread), read: formatNumber(read ?? unread) };
  if (measured) return `${measured} ${text("shapeNotMeasuredIn", figures)}`;
  return read === undefined || unread >= read ? text(keys.all) : text(keys.some, figures);
}

function dependenciesText(b: Briefing, text: BriefingText): string | null {
  const { dependencies, dependencies_total: total, dependencies_unread: unread, read } = b.shape;
  const count = total ?? dependencies.length;
  // The list is capped, so a full one reads as "20+", never an exact count.
  const shown = total === undefined && count >= FACT_ROWS ? `${formatNumber(count)}+` : formatNumber(count);
  return withUnread(text, count > 0 ? text("shapeDependencies", { count, shown }) : null, unread ?? 0, read, {
    all: "shapeDependenciesUnread",
    some: "shapeDependenciesUnreadIn",
  });
}

function connectionsText(b: Briefing, text: BriefingText): string | null {
  const { links, links_total: total, links_unread: unread, read } = b.shape;
  const count = total ?? links.length;
  return withUnread(text, count > 0 ? text("shapeLinks", { count }) : null, unread ?? 0, read, {
    all: "shapeLinksUnread",
    some: "shapeLinksUnreadIn",
  });
}

const FILE_FACTS = [
  ["added", "shapeAdded"],
  ["removed", "shapeRemoved"],
  ["renamed", "shapeRenamed"],
] as const;

/** The measured shape in one line, scoped to the changes that were read. */
export function shapeText(b: Briefing, text: BriefingText): string {
  const { files, read } = b.shape;
  const parts = [
    ...FILE_FACTS.map(([fact, key]) => ((files[fact] ?? 0) > 0 ? text(key, { count: files[fact]! }) : null)),
    dependenciesText(b, text),
    connectionsText(b, text),
  ].filter((part) => part !== null);
  const total = formatNumber(b.window.changes);
  if (read === undefined || read >= b.window.changes) return parts.join(", ") || text("shapeNone");
  const scope = { read: formatNumber(read), total };
  if (parts.length) return `${text("shapeScope", scope)} ${parts.join(", ")}`;
  if (read > 0) return text("shapeNoneScoped", scope);
  return changesPending(b) > 0 ? text("shapeReading") : text("shapeNoneRead", { total });
}
