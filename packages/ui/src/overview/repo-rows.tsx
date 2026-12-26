import * as React from "react";
import type { RepoIndexStatus } from "@repowise-dev/types/repos";
import { formatNumber } from "../lib/format";
import { healthMark } from "../health/tokens";
import { RepoAvatar } from "./repo-avatar";
import { RelativeTime } from "../shared/relative-time";
import { cn } from "../lib/cn";

export interface RepoRow {
  id: string;
  name: string;
  localPath: string;
  /** The row's one destination. `null` when there is nothing to open yet (a
   *  repository never indexed, a directory that is gone): the name then reads
   *  as text, so it never links back to the page it sits on. */
  href: string | null;
  status: RepoIndexStatus;
  /** Latest health score, 0-10. `null` means never analysed, which must not
   *  render as a 0 — that reads as "analysed, and terrible". */
  health: number | null;
  fileCount: number;
  hotspotCount: number;
  docPageCount: number;
  docFreshPageCount: number;
  deadExportCount: number;
  updatedAt: string | null;
  /** Index is behind the working tree. `null` when the comparison could not
   *  run, which is not the same as up to date, so neither gets a marker. */
  indexBehind: boolean | null;
  /** Short SHA the index was built from, when known. */
  indexedCommit?: string | null | undefined;
  /** The repository's latest index job, when it is running or it failed.
   *  Unset when the host does not read jobs, or the last one finished. */
  activity?: RepoRowActivity | null | undefined;
}

export type RepoRowActivity =
  | { kind: "indexing" }
  | { kind: "failed"; reason: string | null };

/** The rows' own words. English by default; a translated host passes its own. */
export interface RepoRowsCopy {
  health: string;
  noHealth: string;
  files: (count: string) => string;
  docsFresh: (pct: number, pages: string) => string;
  hotspots: (count: string) => string;
  unusedExports: (count: string) => string;
  /** `time` is a placeholder the relative time fills in. */
  synced: (time: string) => string;
  colRepository: string;
  colHotspots: string;
  colDocs: string;
  colUnused: string;
  colIndexed: string;
  markMissing: string;
  markNeedsIndex: string;
  markIndexing: string;
  markFailed: string;
  markBehind: string;
  lineNeedsIndex: string;
  lineMissing: string;
  lineIndexing: string;
  lineFailed: (reason: string | null) => string;
}

export const REPO_ROWS_COPY: RepoRowsCopy = {
  health: "Health",
  noHealth: "No health snapshot yet — this repository has not been analysed.",
  files: (n) => `${n} files`,
  docsFresh: (pct, pages) => `${pct}% of ${pages} doc pages fresh`,
  hotspots: (n) => `${n} hotspots`,
  unusedExports: (n) => `${n} unused exports`,
  synced: (time) => `Synced ${time}`,
  colRepository: "Repository",
  colHotspots: "Hotspot files",
  colDocs: "Docs fresh",
  colUnused: "Unused exports",
  colIndexed: "Indexed",
  markMissing: "Directory unavailable",
  markNeedsIndex: "Ready to index",
  markIndexing: "Indexing",
  markFailed: "Index failed",
  markBehind: "Index behind HEAD",
  lineNeedsIndex: "Not indexed yet. Index it to see this repository\u2019s figures.",
  lineMissing:
    "Nothing at this path. Restore the checkout there, or remove the repository.",
  lineIndexing: "First index running. Its figures appear when it finishes.",
  lineFailed: (reason) => (reason ? `The last index failed: ${reason}` : "The last index failed."),
};

export interface RepoRowsProps {
  repos: RepoRow[];
  LinkComponent?: React.ElementType | undefined;
  /**
   * Per-row secondary actions, rendered outside the row's link.
   *
   * The row's one verb is "open this repository" and it belongs to the whole
   * row; anything else the host wants goes here, where it can be an overflow
   * rather than a second competing target. Kept as a slot because deleting a
   * repo needs a confirm dialog and therefore a client boundary, which this
   * component does not have and should not grow.
   */
  actionsFor?: ((repo: RepoRow) => React.ReactNode) | undefined;
  /** The rows' own words. English by default. */
  copy?: Partial<RepoRowsCopy> | undefined;
}

/**
 * A marker that renders only when there is something to do. The directory and
 * index states come first: a repository that is not there, or has no index,
 * cannot also be behind.
 */
export function StatusMark({ repo, copy }: { repo: RepoRow; copy: RepoRowsCopy }) {
  if (repo.status === "missing_dir") {
    return <Mark color="var(--color-error)" label={copy.markMissing} />;
  }
  if (repo.activity?.kind === "indexing") {
    return <Mark color="var(--color-accent-primary)" label={copy.markIndexing} />;
  }
  if (repo.activity?.kind === "failed") {
    return <Mark color="var(--color-error)" label={copy.markFailed} />;
  }
  if (repo.status !== "indexed") {
    return <Mark color="var(--color-warning)" label={copy.markNeedsIndex} />;
  }
  if (repo.indexBehind === true) {
    // Routine, and often true of every row at once: said in grey, without a dot.
    return <span className="text-[11px] text-[var(--color-text-tertiary)]">{copy.markBehind}</span>;
  }
  return null;
}

/**
 * Dot plus word, never a filled pill.
 *
 * A tinted ground, a border and coloured text on a token that repeats once per
 * row tiles into stripes down a list and outweighs the repo names it belongs
 * to. The word stays because these states are amber and amber-adjacent, which
 * is exactly the pair colour alone cannot separate.
 */
function Mark({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium" style={{ color }}>
      <span
        aria-hidden
        className="h-1.5 w-1.5 shrink-0 rounded-full"
        style={{ background: color }}
      />
      {label}
    </span>
  );
}

/** Whether the row has figures worth quoting. A first index still running, or
 *  one that failed, has none: zeros would read as an empty repository. */
export function hasFigures(repo: RepoRow): boolean {
  return repo.status === "indexed" && !(repo.activity && repo.fileCount === 0);
}

/** What a row with no figures says instead: the state, and what to do about it. */
export function stateLine(repo: RepoRow, copy: RepoRowsCopy): string {
  if (repo.status === "missing_dir") return copy.lineMissing;
  if (repo.activity?.kind === "failed") return copy.lineFailed(repo.activity.reason);
  if (repo.activity?.kind === "indexing") return copy.lineIndexing;
  return copy.lineNeedsIndex;
}

function pathSaysMore(repo: RepoRow): boolean {
  const path = repo.localPath.replace(/\\/g, "/").replace(/^\.\//, "").replace(/\/$/, "");
  return path !== "" && path !== "." && path !== repo.name;
}

function docsFreshPct(repo: RepoRow): number | null {
  return repo.docPageCount > 0
    ? Math.round((repo.docFreshPageCount / repo.docPageCount) * 100)
    : null;
}

const LABEL = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const DASH = <span className="text-[var(--color-text-tertiary)]">&mdash;</span>;

/**
 * The repositories on this machine, as one comparison list: a row per
 * repository, its figures in aligned columns so fifteen repositories scan as
 * easily as three.
 *
 * The multi-repo dashboard used to open with four cross-repo totals and put
 * the repos themselves in a card underneath. Summing findings across unrelated
 * repositories produces a number with no action attached to it, so the list is
 * the subject here and the aggregates sit in the ribbon above it.
 *
 * Health leads the columns because it is the figure that decides which repo
 * you open. It is a health mark on the shared five bands, so a repo reads the
 * same word and colour here as on the system map. The checkout path is in the
 * name's tooltip: it repeats the name for most repositories, and is shown only
 * where it matters, on a directory that is gone.
 *
 * Below a 56rem list the columns fold into one figures line under the name,
 * and the action drops beneath it, so a phone never sets a code identifier
 * against a button.
 */
export function RepoRows({ repos, LinkComponent, actionsFor, copy }: RepoRowsProps) {
  const A = LinkComponent ?? "a";
  const c = { ...REPO_ROWS_COPY, ...copy };
  if (repos.length === 0) return null;
  // A column every row would leave empty is not drawn.
  const unused = repos.some((r) => r.deadExportCount > 0);
  const cols = unused
    ? "@4xl:grid-cols-[minmax(0,1fr)_4.75rem_6rem_5.5rem_6rem_8rem]"
    : "@4xl:grid-cols-[minmax(0,1fr)_4.75rem_6rem_5.5rem_8rem]";

  return (
    // Columns by the list's own width, not the viewport's: beside the sidebar
    // a 1024px window leaves about 700px, where five fixed columns would
    // squeeze the name to nothing. Narrower, the row folds to one line.
    <div className="@container">
      {/* Column labels for sighted readers; each cell carries its own label
          for a screen reader, so the list reads the same without them. */}
      <div aria-hidden className="hidden items-end gap-4 pb-2 @4xl:flex">
        <div className={cn("grid min-w-0 flex-1 gap-x-4", cols)}>
          <span className={LABEL}>{c.colRepository}</span>
          <span className={cn(LABEL, "text-right")}>{c.health}</span>
          <span className={cn(LABEL, "text-right")}>{c.colHotspots}</span>
          <span className={cn(LABEL, "text-right")}>{c.colDocs}</span>
          {unused && <span className={cn(LABEL, "text-right")}>{c.colUnused}</span>}
          <span className={LABEL}>{c.colIndexed}</span>
        </div>
        <span className={cn("shrink-0", ACTION_COL)} />
      </div>
      <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-t border-[var(--color-border-default)] p-0">
        {repos.map((repo) => (
          <RepoRowItem
            key={repo.id}
            repo={repo}
            A={A}
            copy={c}
            cols={cols}
            unused={unused}
            actions={actionsFor?.(repo)}
          />
        ))}
      </ul>
    </div>
  );
}

const ACTION_COL = "@4xl:w-[7.5rem]";

function RepoRowItem({
  repo,
  A,
  copy: c,
  cols,
  unused,
  actions,
}: {
  repo: RepoRow;
  A: React.ElementType;
  copy: RepoRowsCopy;
  cols: string;
  unused: boolean;
  actions: React.ReactNode;
}) {
  // No destination, no link: the identity reads as text.
  const Identity = repo.href ? A : "div";
  return (
    <li className="group">
      {/* The link and the actions are siblings, not nested: a button
          inside an anchor is invalid and swallows its own clicks. */}
      <div className="flex flex-col gap-2 py-3.5 transition-colors hover:bg-[var(--color-bg-wash-hover)] @4xl:flex-row @4xl:items-center @4xl:gap-4">
        <Identity
          {...(repo.href ? { href: repo.href } : {})}
          className={cn("grid min-w-0 flex-1 items-center gap-x-4 no-underline", cols)}
        >
          <IdentityCell repo={repo} copy={c} />
          <FigureCells repo={repo} copy={c} unused={unused} />
        </Identity>
        {/* Always drawn in the column layout, empty or not, so a row with no
            action keeps its figures under the header's. */}
        <div
          className={cn(
            "shrink-0 pl-11 @4xl:flex @4xl:justify-end @4xl:pl-0",
            actions == null || actions === false ? "hidden" : "flex",
            ACTION_COL,
          )}
        >
          {actions}
        </div>
      </div>
    </li>
  );
}

/** Avatar, name and state; under them the file count, or the state line. */
function IdentityCell({ repo, copy: c }: { repo: RepoRow; copy: RepoRowsCopy }) {
  const figures = hasFigures(repo);
  // A failed index keeps its reason in view even when older figures remain.
  const failed = repo.activity?.kind === "failed" && figures ? repo.activity : null;
  return (
    <div className="flex min-w-0 items-start gap-3">
      <RepoAvatar name={repo.name} size={32} className="mt-0.5" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          {/* No truncation. If a repo name needs an ellipsis the layout is
              wrong, and a directory name is exactly the string somebody is
              scanning for. */}
          <span
            title={repo.localPath}
            className={cn(
              "text-[15px] font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]",
              repo.href && "group-hover:underline underline-offset-2",
            )}
          >
            {repo.name}
          </span>
          <StatusMark repo={repo} copy={c} />
        </div>
        {/* The path where it says something the name does not: a nested
            checkout, or a directory that is gone. "backend" at "backend" and
            the root at "." repeat the name, so they stay in the tooltip. */}
        {(repo.status === "missing_dir" || pathSaysMore(repo)) && (
          <p className="mt-0.5 font-mono text-[11px] text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
            {repo.localPath}
          </p>
        )}
        {figures ? (
          <>
            <p className="mt-0.5 text-xs tabular-nums text-[var(--color-text-tertiary)]">
              {c.files(formatNumber(repo.fileCount))}
            </p>
            <MobileFigures repo={repo} copy={c} />
          </>
        ) : (
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
            {stateLine(repo, c)}
          </p>
        )}
        {failed && (
          <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
            {c.lineFailed(failed.reason)}
          </p>
        )}
      </div>
    </div>
  );
}

/** Phones: the columns, folded into one line under the name. */
function MobileFigures({ repo, copy: c }: { repo: RepoRow; copy: RepoRowsCopy }) {
  const mark = repo.health === null ? null : healthMark(repo.health);
  const pct = docsFreshPct(repo);
  const parts = [
    mark ? `${c.health} ${mark.value} ${mark.label}` : null,
    repo.hotspotCount > 0 ? c.hotspots(formatNumber(repo.hotspotCount)) : null,
    pct !== null ? c.docsFresh(pct, formatNumber(repo.docPageCount)) : null,
    repo.deadExportCount > 0 ? c.unusedExports(formatNumber(repo.deadExportCount)) : null,
  ].filter(Boolean);
  return (
    <p className="mt-1 text-xs tabular-nums text-[var(--color-text-secondary)] @4xl:hidden">
      {parts.join(" · ")}
      {repo.updatedAt && (
        <span className="text-[var(--color-text-tertiary)]">
          {parts.length > 0 ? " · " : ""}
          <RelativeTime date={repo.updatedAt} template={c.synced("{time}")} />
        </span>
      )}
    </p>
  );
}

/** Desktop: one cell per column, each with its label for a screen reader. */
function FigureCells({
  repo,
  copy: c,
  unused,
}: {
  repo: RepoRow;
  copy: RepoRowsCopy;
  unused: boolean;
}) {
  const figures = hasFigures(repo);
  const pct = docsFreshPct(repo);
  const cell = "hidden text-right text-sm tabular-nums text-[var(--color-text-primary)] @4xl:block";
  return (
    <>
      <div className="hidden text-right @4xl:block">
        <span className="sr-only">{c.health}: </span>
        <HealthFigure health={figures ? repo.health : null} copy={c} />
      </div>
      <p className={cell}>
        <span className="sr-only">{c.colHotspots}: </span>
        {figures ? formatNumber(repo.hotspotCount) : DASH}
      </p>
      <p className={cell}>
        <span className="sr-only">{c.colDocs}: </span>
        {figures && pct !== null ? `${pct}%` : DASH}
      </p>
      {unused && (
        <p className={cell}>
          <span className="sr-only">{c.colUnused}: </span>
          {figures ? formatNumber(repo.deadExportCount) : DASH}
        </p>
      )}
      <div className="hidden text-xs text-[var(--color-text-secondary)] @4xl:block">
        <span className="sr-only">{c.colIndexed}: </span>
        {figures && repo.updatedAt ? <RelativeTime date={repo.updatedAt} /> : DASH}
        {figures && repo.updatedAt && repo.indexedCommit && (
          <p className="mt-0.5 font-mono text-[11px] text-[var(--color-text-tertiary)]">
            {repo.indexedCommit}
          </p>
        )}
      </div>
    </>
  );
}

function HealthFigure({ health, copy: c }: { health: number | null; copy: RepoRowsCopy }) {
  const mark = health === null ? null : healthMark(health);
  if (mark === null) {
    return (
      <span title={c.noHealth} className="text-[var(--color-text-tertiary)]">
        &mdash;
      </span>
    );
  }
  return (
    <>
      <p className="text-[18px] font-semibold leading-none tabular-nums" style={{ color: mark.color }}>
        {mark.value}
      </p>
      <p className="mt-1 text-[11px]" style={{ color: mark.color }}>
        {mark.label}
      </p>
    </>
  );
}
