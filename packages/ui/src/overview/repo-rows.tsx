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
  /** The same, with the short SHA the index was built from. */
  syncedAt: (time: string, commit: string) => string;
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
  syncedAt: (time, commit) => `Synced ${time} at ${commit}`,
  markMissing: "Directory unavailable",
  markNeedsIndex: "Ready to index",
  markIndexing: "Indexing",
  markFailed: "Index failed",
  markBehind: "Index behind HEAD",
  lineNeedsIndex: "Not indexed yet. Index it to see this repository\u2019s figures.",
  lineMissing:
    "Nothing at this path. Restore the checkout there, or remove it from the workspace.",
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
function StatusMark({ repo, copy }: { repo: RepoRow; copy: RepoRowsCopy }) {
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
    return <Mark color="var(--color-caution)" label={copy.markBehind} />;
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

/** The figures line: every number carries the noun it counts. */
function figuresFor(repo: RepoRow, copy: RepoRowsCopy): string[] {
  // An index still being built has no figures worth quoting: zeros would read
  // as an empty repository.
  if (repo.status !== "indexed" || (repo.activity?.kind === "indexing" && repo.fileCount === 0)) {
    return [];
  }
  const parts = [copy.files(formatNumber(repo.fileCount))];
  if (repo.docPageCount > 0) {
    const pct = Math.round((repo.docFreshPageCount / repo.docPageCount) * 100);
    parts.push(copy.docsFresh(pct, formatNumber(repo.docPageCount)));
  }
  if (repo.hotspotCount > 0) parts.push(copy.hotspots(formatNumber(repo.hotspotCount)));
  if (repo.deadExportCount > 0) {
    parts.push(copy.unusedExports(formatNumber(repo.deadExportCount)));
  }
  return parts;
}

/** What a row with no figures says instead: the state, and what to do about it. */
function stateLine(repo: RepoRow, copy: RepoRowsCopy): string {
  if (repo.status === "missing_dir") return copy.lineMissing;
  if (repo.activity?.kind === "failed") return copy.lineFailed(repo.activity.reason);
  if (repo.activity?.kind === "indexing") return copy.lineIndexing;
  return copy.lineNeedsIndex;
}

/**
 * The repositories on this machine, as hairline rows.
 *
 * The multi-repo dashboard used to open with four cross-repo totals and put
 * the repos themselves in a card underneath. Summing findings across unrelated
 * repositories produces a number with no action attached to it — there is no
 * thing you do about "the total dead code across your side project and your
 * monorepo" — so the list is the subject here and the aggregates moved into
 * the ribbon above it.
 *
 * Health leads the right-hand column because it is the figure that decides
 * which repo you open. It is a health mark on the shared five bands, so a
 * repo reads the same word and colour here as on the system map.
 */
export function RepoRows({ repos, LinkComponent, actionsFor, copy }: RepoRowsProps) {
  const A = LinkComponent ?? "a";
  const c = { ...REPO_ROWS_COPY, ...copy };
  if (repos.length === 0) return null;

  return (
    <ul className="m-0 list-none divide-y divide-[var(--color-border-default)] border-t border-[var(--color-border-default)] p-0">
      {repos.map((repo) => {
        const figures = figuresFor(repo, c);
        // A failed index keeps its reason in view even when older figures remain.
        const failed = repo.activity?.kind === "failed" && figures.length > 0;
        // No destination, no link: the identity reads as text.
        const Identity = repo.href ? A : "div";
        const actions = actionsFor?.(repo);
        const mark = repo.health === null ? null : healthMark(repo.health);

        return (
          <li key={repo.id} className="group">
            {/* The link and the actions are siblings, not nested: a button
                inside an anchor is invalid and swallows its own clicks. */}
            <div className="flex items-start gap-3 py-3.5 transition-colors hover:bg-[var(--color-bg-wash-hover)] sm:gap-4">
              <Identity
                {...(repo.href ? { href: repo.href } : {})}
                className="flex min-w-0 flex-1 items-start gap-3 no-underline sm:gap-4"
              >
                <RepoAvatar name={repo.name} size={32} className="mt-0.5" />

                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                    {/* No truncation. If a repo name needs an ellipsis the
                        layout is wrong, and a directory name is exactly the
                        string somebody is scanning for. */}
                    <span
                      className={cn(
                        "text-[15px] font-medium text-[var(--color-text-primary)]",
                        repo.href &&
                          "transition-colors group-hover:text-[var(--color-accent-primary)]",
                      )}
                    >
                      {repo.name}
                    </span>
                    <StatusMark repo={repo} copy={c} />
                  </div>

                  <p className="mt-0.5 font-mono text-[11px] text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
                    {repo.localPath}
                  </p>

                  <p className="mt-1.5 text-xs tabular-nums text-[var(--color-text-secondary)]">
                    {figures.length > 0 ? (
                      figures.join(" · ")
                    ) : (
                      <span className="text-[var(--color-text-tertiary)]">{stateLine(repo, c)}</span>
                    )}
                    {repo.updatedAt && repo.status === "indexed" && (
                      <span className="text-[var(--color-text-tertiary)]">
                        {figures.length > 0 ? " · " : " "}
                        <RelativeTime
                          date={repo.updatedAt}
                          template={
                            repo.indexedCommit
                              ? c.syncedAt("{time}", repo.indexedCommit)
                              : c.synced("{time}")
                          }
                        />
                      </span>
                    )}
                  </p>
                  {failed && repo.activity?.kind === "failed" && (
                    <p className="mt-1 text-xs text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
                      {c.lineFailed(repo.activity.reason)}
                    </p>
                  )}
                </div>
              </Identity>

              <div className="flex shrink-0 items-start gap-2 sm:gap-4">
                <div className="w-[74px] text-right sm:w-[92px]">
                  <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
                    {c.health}
                  </p>
                  {repo.health === null || mark === null ? (
                    <p
                      className="mt-1 text-[15px] leading-none text-[var(--color-text-tertiary)]"
                      title={c.noHealth}
                    >
                      &mdash;
                    </p>
                  ) : (
                    <>
                      <p
                        className="mt-1 text-[22px] font-semibold leading-none tabular-nums"
                        style={{ color: mark.color }}
                      >
                        {mark.value}
                      </p>
                      <p
                        className="mt-1 text-[11px]"
                        style={{ color: mark.color }}
                      >
                        {mark.label}
                      </p>
                    </>
                  )}
                </div>
                {actions}
              </div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
