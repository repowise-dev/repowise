/**
 * The Refactoring page's opening read: the figure, two lines, and the chips
 * that filter the list to the subsets the lines name.
 *
 * Every figure in the prose comes off the repository rollup the board already
 * loads. The chip counts come off the page's facets instead, because a chip
 * filters the list and must count what the click will show: the facets follow
 * the status and scope the list is in, and the rollup does not.
 */

import type { ReactNode } from "react";

import { PageLede } from "../shared/page-lede";
import { FilterChip } from "../health/code-health-controls";
import { formatNumber } from "../lib/format";
import { STRUCTURAL_TYPES } from "./types";
import type {
  RefactoringOpportunityPage,
  RefactoringOpportunityRollup,
} from "@repowise-dev/types/refactoring";
import type { QueueCounts } from "@repowise-dev/types/queue";
import { ACTION_LINK } from "../shared/link-styles";

/** The page's facet counts, by facet then value. */
export type RefactoringFacets = RefactoringOpportunityPage["facets"];

export interface RefactoringLedeProps {
  /** The repository rollup. Absent or unavailable and the lede does not render. */
  summary?: RefactoringOpportunityRollup | null | undefined;
  /** The plans' count vocabulary; names how many of the open ones are worth doing now. */
  counts?: QueueCounts | null | undefined;
  /** Files indexed, for the all-clear line. */
  indexedFileCount?: number | undefined;
  /** The page's facet counts. Absent and the chips do not render. */
  facets?: RefactoringFacets | null | undefined;
  /** Whether the list is narrowed to small effort, which the Quick wins chip toggles. */
  quickWinsActive?: boolean;
  onToggleQuickWins?: (() => void) | undefined;
  /** Jump to the structural set. A link, not a filter: it changes the tab. */
  onSeeStructural?: (() => void) | undefined;
  /** Rendered under the prose. */
  action?: ReactNode;
}

/** Counts summed over the structural lead types. */
function sumStructural(byType: Record<string, number> | undefined): number {
  return (STRUCTURAL_TYPES as readonly string[]).reduce((n, type) => n + (byType?.[type] ?? 0), 0);
}

function plural(n: number, one: string, many: string): string {
  return `${formatNumber(n)} ${n === 1 ? one : many}`;
}

/** The chips that filter the list to the subsets the lede names. */
function LedeChips({
  facets,
  quickWinsActive,
  onToggleQuickWins,
  onSeeStructural,
}: Pick<
  RefactoringLedeProps,
  "facets" | "onToggleQuickWins" | "onSeeStructural"
> & { quickWinsActive: boolean }) {
  const quickWins = facets?.effort?.S ?? 0;
  const structuralShown = sumStructural(facets?.lead_type);
  const showQuickWins = onToggleQuickWins && (quickWins > 0 || quickWinsActive);
  const showStructural = onSeeStructural && structuralShown > 0;
  if (!showQuickWins && !showStructural) return null;
  return (
    <div
      className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1"
      role="group"
      aria-label="Filter the list"
    >
      {showQuickWins ? (
        <FilterChip active={quickWinsActive} onClick={onToggleQuickWins}>
          Quick wins{" "}
          <span className="font-mono tabular-nums">{formatNumber(quickWins)}</span>
        </FilterChip>
      ) : null}
      {showStructural ? (
        <button
          type="button"
          onClick={onSeeStructural}
          className={`rounded text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`}
        >
          See the{" "}
          <span className="font-mono tabular-nums">{formatNumber(structuralShown)}</span>{" "}
          structural
        </button>
      ) : null}
    </div>
  );
}

export function RefactoringLede({
  summary,
  counts,
  indexedFileCount,
  facets,
  quickWinsActive = false,
  onToggleQuickWins,
  onSeeStructural,
  action,
}: RefactoringLedeProps) {
  // No analysis is a different state from no work, and the board says which.
  if (!summary || summary.status !== "available") return null;

  const total = summary.opportunities_total;
  const files = summary.files_total;
  if (total === 0) {
    return (
      <PageLede
        label="Open opportunities"
        value="0"
        unit={
          indexedFileCount ? `across ${formatNumber(indexedFileCount)} indexed files` : undefined
        }
        layout="beside"
        action={action}
      >
        <p>
          <span className="font-medium text-[var(--color-text-primary)]">
            Nothing is worth splitting, cutting or extracting right now.
          </span>{" "}
          New opportunities appear here as files grow or cycles form.
        </p>
      </PageLede>
    );
  }
  const steps = summary.steps_total;
  const mechanical = summary.mechanical_steps_total;
  const judgment = summary.judgment_steps_total;

  const structural = sumStructural(summary.by_lead_type);
  const local = Math.max(0, total - structural);

  return (
    <PageLede
      label="Open opportunities"
      value={formatNumber(total)}
      unit={
        files
          ? `one per file, across ${plural(files, "file", "files")}` +
            // The plans Fix first takes, the board's own count: "worth doing
            // first" is Fix first's due items, a count of a different unit.
            (counts ? `; ${formatNumber(counts.eligible)} in the Fix first queue` : "")
          : undefined
      }
      action={action}
    >
      <p>
        <span className="font-medium text-[var(--color-text-primary)]">
          {structural > 0
            ? `${plural(structural, "changes", "change")} a file's shape; ${plural(local, "is", "are")} local.`
            : "All of it is local."}
        </span>{" "}
        Local work lifts a slice of a long function or tidies a repeated block, worth doing while
        you are in the file.
      </p>
      {steps > 0 ? (
        <p>
          <span className="font-medium text-[var(--color-text-primary)]">
            {formatNumber(mechanical)} of {plural(steps, "step is", "steps are")} mechanical,
          </span>{" "}
          ready to hand to an agent as written
          {judgment > 0
            ? `; the other ${plural(judgment, "wants", "want")} a person's judgment first.`
            : "."}
        </p>
      ) : null}
      <LedeChips
        facets={facets}
        quickWinsActive={quickWinsActive}
        onToggleQuickWins={onToggleQuickWins}
        onSeeStructural={onSeeStructural}
      />
    </PageLede>
  );
}
