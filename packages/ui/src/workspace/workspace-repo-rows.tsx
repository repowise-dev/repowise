import type { ElementType, ReactNode } from "react";
import { FolderGit2 } from "lucide-react";

import {
  REPO_ROWS_COPY,
  StatusMark,
  hasFigures,
  stateLine,
  type RepoRow,
  type RepoRowsCopy,
} from "../overview/repo-rows";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { HealthBar } from "./health-bar";
import { NAME_LINK } from "./page-section";

export interface WorkspaceRepoRow {
  /** Name, index state and health; `href` opens the repository. */
  repo: RepoRow;
  /** One sentence on what it is; empty when nothing says. */
  purpose: string;
  healthHref: string | null;
  /** How many changes in the window; null when that is not known. */
  changes: number | null;
  changesHref: string | null;
  /** What it calls, uses and is used by, in words; null when that is not known. */
  connected: string | null;
  connectedHref: string | null;
  /** Shown only for a row that needs something done. */
  action?: ReactNode;
}

export interface WorkspaceRepoRowsCopy {
  repository: string;
  health: string;
  /** Names the window too: the rows hold only numbers. */
  changes: string;
  /** "2 changes", for a narrow screen, where the titles are not drawn. */
  changeCount: (count: number) => string;
  connected: string;
  rows?: Partial<RepoRowsCopy>;
}

const COLS = "@3xl:grid-cols-[minmax(0,1.15fr)_11.5rem_8.5rem_minmax(0,1.35fr)]";
const CELL = "text-[13px] leading-snug text-[var(--color-text-secondary)] [overflow-wrap:anywhere]";

/** A workspace's repositories: health, what changed in the window and what each connects to. */
export function WorkspaceRepoRows({
  rows,
  copy,
  LinkComponent,
}: {
  rows: readonly WorkspaceRepoRow[];
  copy: WorkspaceRepoRowsCopy;
  LinkComponent?: ElementType | undefined;
}) {
  const words = { ...REPO_ROWS_COPY, ...copy.rows };
  return (
    <div className="@container">
      <div
        aria-hidden
        className={cn(
          "hidden items-end gap-x-6 border-b border-[var(--color-border-default)] py-2 text-xs text-[var(--color-text-tertiary)] @3xl:grid",
          COLS,
        )}
      >
        <span>{copy.repository}</span>
        <span>{copy.health}</span>
        <span>{copy.changes}</span>
        <span>{copy.connected}</span>
      </div>
      {rows.some((r) => r.changes !== null) && (
        <p aria-hidden className={cn(CELL, "pt-2.5 @3xl:hidden")}>
          {copy.changes}
        </p>
      )}
      <ul className="m-0 list-none p-0">
        {rows.map((row) => (
          <Row key={row.repo.id} row={row} copy={copy} words={words} Link={LinkComponent ?? "a"} />
        ))}
      </ul>
    </div>
  );
}

function Row({
  row,
  copy,
  words,
  Link,
}: {
  row: WorkspaceRepoRow;
  copy: WorkspaceRepoRowsCopy;
  words: RepoRowsCopy;
  Link: ElementType;
}) {
  const { repo } = row;
  const figures = hasFigures(repo);
  const note = !figures || repo.activity?.kind === "failed" ? stateLine(repo, words) : null;
  return (
    <li
      className={cn(
        "grid grid-cols-1 items-center gap-x-6 gap-y-2 border-b border-[var(--color-border-default)] py-3",
        COLS,
      )}
    >
      <div className="flex min-w-0 items-start gap-2.5">
        <FolderGit2
          aria-hidden
          strokeWidth={1.75}
          className="mt-0.5 size-[18px] shrink-0 text-[var(--color-text-secondary)]"
        />
        <div className="min-w-0">
          <h3
            title={repo.localPath}
            className="flex flex-wrap items-center gap-x-2.5 text-[15px] font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere]"
          >
            {repo.href ? (
              <Link href={repo.href} className={NAME_LINK}>
                {repo.name}
              </Link>
            ) : (
              repo.name
            )}
            <StatusMark repo={repo} copy={words} />
          </h3>
          {row.purpose && <p className={cn(CELL, "mt-0.5")}>{row.purpose}</p>}
          {note && <p className={cn(CELL, "mt-0.5")}>{note}</p>}
          {row.action && <div className="mt-1.5">{row.action}</div>}
        </div>
      </div>
      {/* Every cell is drawn, empty or not, so the columns hold. */}
      <div className={cn("pl-7 @3xl:pl-0", !figures && "hidden @3xl:block")}>
        {figures && <Health score={repo.health} href={row.healthHref} label={copy.health} none={words.noHealth} Link={Link} />}
      </div>
      <div className={cn("pl-7 @3xl:pl-0", row.changes === null && "hidden @3xl:block")}>
        {row.changes !== null && (
          <Cell label={copy.changes} href={row.changesHref} name={copy.changeCount(row.changes)} Link={Link}>
            <span className="@3xl:hidden">{copy.changeCount(row.changes)}</span>
            <span className="hidden @3xl:inline">{formatNumber(row.changes)}</span>
          </Cell>
        )}
      </div>
      <div className={cn("pl-7 @3xl:pl-0", !row.connected && "hidden @3xl:block")}>
        <Cell label={copy.connected} href={row.connectedHref} Link={Link}>
          {row.connected}
        </Cell>
      </div>
    </li>
  );
}

function Health({
  score,
  href,
  label,
  none,
  Link,
}: {
  score: RepoRow["health"];
  href: string | null;
  label: string;
  none: string;
  Link: ElementType;
}) {
  if (score === null) return <p className={CELL}>{none}</p>;
  if (!href) return <HealthBar score={score} className="max-w-56" />;
  return (
    <Link
      href={href}
      className="block max-w-56 rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
    >
      <span className="sr-only">{label}: </span>
      <HealthBar score={score} />
    </Link>
  );
}

function Cell({
  label,
  href,
  name,
  Link,
  children,
}: {
  label: string;
  href: string | null;
  /** What the link is called, when its text alone does not say. */
  name?: string;
  Link: ElementType;
  children: ReactNode;
}) {
  if (!children) return null;
  return (
    <p className={CELL}>
      <span className="sr-only">{label}: </span>
      {href ? (
        <Link href={href} aria-label={name} className={NAME_LINK}>
          {children}
        </Link>
      ) : (
        children
      )}
    </p>
  );
}
