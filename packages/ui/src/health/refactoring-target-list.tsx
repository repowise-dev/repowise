"use client";

import { EmptyState } from "../shared/empty-state";
import { ACTION_LINK } from "../shared/link-styles";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { RefactoringOpportunity } from "@repowise-dev/types/refactoring";
import {
  HealthWorkItemCard,
  type HealthWorkItem,
  type HealthWorkItemFinding,
  type FindingStatus,
} from "./refactoring-card";

/** Rows mounted per step, so a consumer handing over a long array stays light. */
const ROW_PAGE = 20;

export interface HealthWorkQueueListProps {
  targets: HealthWorkItem[];
  onSelect?: ((target: HealthWorkItem) => void) | undefined;
  onStatusChange?: ((findingId: string, status: FindingStatus) => void) | undefined;
  onGeneratePrompt?: ((target: HealthWorkItem) => void) | undefined;
  /** Per-row lazy fetch of a file's findings; see `RefactoringCardProps`. */
  onLoadFindings?:
    | ((filePath: string) => Promise<HealthWorkItemFinding[]>)
    | undefined;
  /** Resolve a file's composed refactoring opportunity, on first expand. */
  onLoadOpportunity?:
    | ((filePath: string) => Promise<RefactoringOpportunity | null>)
    | undefined;
  refactoringOpportunityHref?: ((opportunityId: string) => string) | undefined;
  emptyMessage?: string;
  /** Wired to the host's filter reset; shows a Clear filters action when set. */
  onClearFilters?: (() => void) | undefined;
  /** File path of the row to mark (a point picked on the graph). */
  highlightedPath?: string | null | undefined;
  /** Bulk triage selection, by file path. */
  selectedPaths?: ReadonlySet<string> | undefined;
  onToggleSelect?: ((target: HealthWorkItem) => void) | undefined;
}

export function HealthWorkQueueList({
  targets,
  onSelect,
  onStatusChange,
  onGeneratePrompt,
  onLoadFindings,
  onLoadOpportunity,
  refactoringOpportunityHref,
  emptyMessage = "No health work items match these filters",
  onClearFilters,
  highlightedPath,
  selectedPaths,
  onToggleSelect,
}: HealthWorkQueueListProps) {
  const [visible, setVisible] = useState(ROW_PAGE);

  // A new list is a new question — re-filtering or re-sorting must not leave
  // the reader several pages deep in results they have not seen.
  useEffect(() => {
    setVisible(ROW_PAGE);
  }, [targets]);

  // The row carries the only anchor the graph can scroll to, so open enough
  // steps to include a highlighted row past the window.
  const highlightIndex = useMemo(
    () =>
      highlightedPath ? targets.findIndex((t) => t.file_path === highlightedPath) : -1,
    [targets, highlightedPath],
  );
  const shown = Math.max(
    visible,
    highlightIndex >= 0 ? Math.ceil((highlightIndex + 1) / ROW_PAGE) * ROW_PAGE : 0,
  );

  // Arrow keys walk the queue. Each row's path button is its focus
  // anchor, so this moves between files without stealing Tab from the controls
  // inside an expanded row.
  const listRef = useRef<HTMLDivElement | null>(null);
  const onArrowKey = useCallback((e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const list = listRef.current;
    if (!list) return;
    const headers = [...list.querySelectorAll<HTMLButtonElement>("[data-work-item-header]")];
    const here = headers.findIndex((h) => h.contains(e.target as Node));
    if (here === -1) return;
    // Swallowed at either end too: an arrow that scrolls the page away from
    // the list reads as the key having done nothing.
    e.preventDefault();
    headers[here + (e.key === "ArrowDown" ? 1 : -1)]?.focus();
  }, []);

  if (targets.length === 0) {
    return (
      <EmptyState
        tone="filtered"
        title={emptyMessage}
        {...(onClearFilters ? { action: { label: "Clear filters", onClick: onClearFilters } } : {})}
      />
    );
  }
  const remaining = targets.length - shown;
  return (
    <>
      <div
        className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"
        onKeyDown={onArrowKey}
        ref={listRef}
      >
        {targets.slice(0, shown).map((t) => (
          <HealthWorkItemCard
            key={t.file_path}
            target={t}
            onSelect={onSelect}
            onStatusChange={onStatusChange}
            onGeneratePrompt={onGeneratePrompt}
            onLoadFindings={onLoadFindings}
            onLoadOpportunity={onLoadOpportunity}
            refactoringOpportunityHref={refactoringOpportunityHref}
            highlighted={highlightedPath === t.file_path}
            selected={selectedPaths?.has(t.file_path) ?? false}
            onToggleSelect={onToggleSelect}
          />
        ))}
      </div>
      {remaining > 0 ? (
        <button
          type="button"
          onClick={() => setVisible(shown + ROW_PAGE)}
          className={`mt-3 rounded text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`}
        >
          Show {Math.min(ROW_PAGE, remaining)} more ({remaining} remaining)
        </button>
      ) : null}
    </>
  );
}

export type { FindingStatus, HealthWorkItem } from "./refactoring-card";

/** @deprecated Use HealthWorkQueueList; this is a health triage queue. */
export type RefactoringTargetListProps = HealthWorkQueueListProps;
export const RefactoringTargetList = HealthWorkQueueList;
export type { RefactoringTarget } from "./refactoring-card";
