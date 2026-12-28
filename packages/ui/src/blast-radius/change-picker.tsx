"use client";

import { useMemo, useState, type ReactNode } from "react";
import { ChevronDown, GitBranch, GitCommitHorizontal, GitPullRequest, Pencil } from "lucide-react";
import type { ChangeCandidate, ChangeCandidateKind, ChangeCandidatesResponse } from "@repowise-dev/types/blast-radius";
import { Popover, PopoverContent, PopoverTrigger } from "../ui/popover";
import { Spinner } from "../ui/spinner";
import { Segmented, type SegmentOption } from "../shared/segmented";
import { formatNumber, formatRelativeTimeOrNull } from "../lib/format";
import { cn } from "../lib/cn";

/** In picker order: work in progress, then merge or pull requests, branches, commits. */
const KIND_LABEL: Record<ChangeCandidateKind, string> = {
  working_tree: "Working tree",
  // Never a tab today (a link opens one); the forge's own word names each one.
  change_request: "Change requests",
  branch: "Branches",
  commit: "Commits",
};

const KIND_ICON: Record<ChangeCandidateKind, typeof GitBranch> = {
  working_tree: Pencil,
  change_request: GitPullRequest,
  branch: GitBranch,
  commit: GitCommitHorizontal,
};

const SHOWN = 5;
const RECENT_MS = 7 * 24 * 60 * 60 * 1000;

function plural(n: number, word: string): string {
  return `${formatNumber(n)} ${word}${n === 1 ? "" : "s"}`;
}

/** The line under a change's name: what it holds and when. */
export function changeMeta(c: ChangeCandidate): string {
  const parts: string[] = [];
  if (c.kind === "commit") parts.push(c.label);
  if (c.kind === "change_request" && c.author) parts.push(c.author);
  if (c.kind === "branch" && c.ahead !== null) parts.push(`${plural(c.ahead, "commit")} ahead`);
  if (c.files_changed !== null) parts.push(plural(c.files_changed, "file"));
  const when = formatRelativeTimeOrNull(c.committed_at, "");
  if (when) parts.push(when);
  if (c.kind === "branch" && c.is_current) parts.push("checked out");
  if (c.kind === "branch" && c.pushed === false) parts.push("local only");
  return parts.join(", ");
}

/** A change's name: a commit by its subject, a merge or pull request as "!12 title", anything else by its label. */
export function changeName(c: ChangeCandidate): string {
  if (c.kind === "change_request") return [c.label, c.title].filter(Boolean).join(" ");
  return c.kind === "commit" ? (c.title ?? c.label) : c.label;
}

/** Recent work up front; a branch idle for a week is usually done or abandoned. */
function isRecent(c: ChangeCandidate, now: number): boolean {
  if (c.kind !== "branch" || c.is_current) return true;
  const at = c.committed_at ? Date.parse(c.committed_at) : NaN;
  return !Number.isNaN(at) && now - at < RECENT_MS;
}

/** Whether a host's slot renders anything: null, undefined and false leave the view's own content. */
export function filled(slot: ReactNode): boolean {
  return slot != null && slot !== false;
}

/**
 * A host's mark for one change in the list (its own verdict, say); null for
 * none. Text or a mark only: it sits inside the row's button, so never a link
 * or another control.
 */
export type ChangeBadge = (change: ChangeCandidate) => ReactNode;

function ChangeRow({
  c,
  active,
  onSelect,
  badge,
}: {
  c: ChangeCandidate;
  active: boolean;
  onSelect: () => void;
  badge: ReactNode;
}) {
  const marked = filled(badge);
  const text = (
    <>
      <span
        className={cn(
          "block text-xs text-[var(--color-text-primary)] [overflow-wrap:anywhere]",
          c.kind === "branch" ? "font-mono" : "font-medium",
          active && "font-semibold",
        )}
      >
        {changeName(c)}
      </span>
      {c.kind === "branch" && c.title && (
        <span className="block text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{c.title}</span>
      )}
      <span className="block text-[11px] text-[var(--color-text-tertiary)]">{changeMeta(c)}</span>
    </>
  );
  return (
    <li>
      <button
        type="button"
        aria-current={active ? "true" : undefined}
        onClick={onSelect}
        title={c.title ?? c.label}
        className={cn(
          "w-full rounded-md px-2 py-1.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
          active ? "bg-[var(--color-bg-selected,var(--color-bg-elevated))]" : "hover:bg-[var(--color-bg-elevated)]",
          marked && "flex items-start gap-3",
        )}
      >
        {marked ? (
          <>
            <span className="min-w-0 flex-1">{text}</span>
            <span className="shrink-0 whitespace-nowrap text-xs text-[var(--color-text-secondary)]">{badge}</span>
          </>
        ) : (
          text
        )}
      </button>
    </li>
  );
}

function ChangeList({
  rows,
  selectedId,
  onSelect,
  badge,
}: {
  rows: ChangeCandidate[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  badge: ChangeBadge | undefined;
}) {
  const [all, setAll] = useState(false);
  const now = Date.now();
  const recent = rows.filter((c) => isRecent(c, now));
  const lead = (recent.length > 0 ? recent : rows).slice(0, SHOWN);
  // The picked change stays visible even when it sits past the cut.
  const shown = all ? rows : rows.filter((c) => lead.includes(c) || c.id === selectedId);
  const hidden = rows.length - shown.length;
  if (rows.length === 0) return <p className="px-2 py-3 text-xs text-[var(--color-text-tertiary)]">Nothing matches.</p>;
  return (
    <>
      <ul className="max-h-72 space-y-0.5 overflow-y-auto">
        {shown.map((c) => (
          <ChangeRow key={c.id} c={c} active={c.id === selectedId} onSelect={() => onSelect(c.id)} badge={badge?.(c)} />
        ))}
      </ul>
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setAll(true)}
          className="px-2 text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
        >
          Show {hidden} older
        </button>
      )}
    </>
  );
}

/**
 * The kinds worth a tab. A kind the host cannot offer at all is left out
 * rather than shown disabled: the working tree without a checkout, merge or
 * pull requests where none are listed (a link opens one; none is listed).
 */
function kindOptions(data: ChangeCandidatesResponse): SegmentOption<ChangeCandidateKind>[] {
  const offered = (Object.keys(KIND_LABEL) as ChangeCandidateKind[]).filter((kind) => {
    if (kind === "change_request") return data.changes.some((c) => c.kind === "change_request");
    if (kind === "working_tree") return data.working_tree_supported;
    return true;
  });
  return offered.map((kind) => {
    const n = data.changes.filter((c) => c.kind === kind).length;
    let disabledReason: string | undefined;
    if (n === 0 && kind !== "commit" && !data.working_tree_supported)
      disabledReason = "Shows when Repowise runs next to the checkout";
    else if (n === 0)
      disabledReason =
        kind === "working_tree" ? "No uncommitted changes" : kind === "branch" ? "No branch is ahead of the default branch" : "No indexed commits yet";
    return { value: kind, label: KIND_LABEL[kind], count: n > 0 ? String(n) : undefined, disabledReason };
  });
}

/**
 * Which change is under review, as one compact control: the picked change's
 * name, opening to its siblings by kind (working tree, branches, commits)
 * with a search. Recent, pushed branches lead; the rest are one click away.
 * A server without a checkout offers commits only and says why.
 */
export function ChangePicker({
  data,
  loading = false,
  selected,
  onSelect,
  badge,
  footer,
}: {
  data: ChangeCandidatesResponse | undefined;
  loading?: boolean;
  /** The change under review, listed or read off a link. */
  selected: ChangeCandidate | undefined;
  onSelect: (id: string) => void;
  /** A host's mark beside each listed change. */
  badge?: ChangeBadge | undefined;
  /** A host's line under the list (a link to every change it knows of). */
  footer?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<ChangeCandidateKind | null>(null);
  const activeKind = kind ?? selected?.kind ?? data?.changes[0]?.kind ?? "commit";
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.changes ?? []).filter(
      (c) => c.kind === activeKind && (!q || `${c.label} ${c.title ?? ""}`.toLowerCase().includes(q)),
    );
  }, [data, activeKind, query]);
  const Icon = selected ? KIND_ICON[selected.kind] : GitBranch;

  if (loading && !selected)
    return (
      <span className="inline-flex h-8 items-center gap-2 rounded-md border border-[var(--color-border-default)] px-2.5 text-xs text-[var(--color-text-secondary)]">
        <Spinner size="xs" />
        Reading your branches and commits...
      </span>
    );

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={selected ? `Change under review: ${changeName(selected)}. Pick another` : "Pick a change to review"}
          className="inline-flex min-h-8 max-sm:min-h-10 min-w-0 max-w-full items-center gap-2 rounded-lg py-1.5 border border-[var(--color-border-default)] bg-[var(--color-bg-surface)] px-2.5 text-left text-xs hover:border-[var(--color-border-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <Icon className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-tertiary)]" aria-hidden />
          <span className={cn("min-w-0 font-medium text-[var(--color-text-primary)] [overflow-wrap:anywhere]", selected?.kind === "branch" && "font-mono")}>
            {selected ? changeName(selected) : "Pick a change"}
          </span>
          {loading && <Spinner size="xs" />}
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-tertiary)]" aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" aria-label="Changes to review" className="w-[min(26rem,calc(100vw-2rem))] space-y-2 p-2">
        {data ? (
          <>
            <Segmented label="Kind of change" value={activeKind} options={kindOptions(data)} onChange={setKind} />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={`Search ${KIND_LABEL[activeKind].toLowerCase()}`}
              aria-label="Search changes"
              className="w-full rounded-md border border-[var(--color-border-default)] bg-[var(--color-bg-surface)] px-2 py-1 text-xs text-[var(--color-text-primary)] focus:outline-none focus:ring-1 focus:ring-[var(--color-focus-ring)]"
            />
            <ChangeList
              key={`${activeKind}:${query}`}
              rows={rows}
              selectedId={selected?.id ?? null}
              onSelect={(id) => {
                setOpen(false);
                onSelect(id);
              }}
              badge={badge}
            />
          </>
        ) : (
          <p className="px-2 py-3 text-xs text-[var(--color-text-tertiary)]">Reading your branches and commits...</p>
        )}
        {filled(footer) && (
          <div className="border-t border-[var(--color-border-default)] px-2 pt-2 text-xs">{footer}</div>
        )}
      </PopoverContent>
    </Popover>
  );
}
