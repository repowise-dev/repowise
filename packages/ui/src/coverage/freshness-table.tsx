"use client";

import { useMemo, useState } from "react";
import { Button } from "../ui/button";
import { EmptyState } from "../shared/empty-state";
import { VirtualizedTable } from "../shared/virtualized-table";
import { cn } from "../lib/cn";
import { statusLabel, type FreshnessStatus } from "../lib/confidence";
import {
  formatConfidence,
  formatDateTime,
  formatNumber,
} from "../lib/format";
import { getPageTypeLabel } from "../lib/page-types";
import type { DocPageSummary } from "@repowise-dev/types/docs";
import { PathText } from "../shared/path-text";
import { RelativeTime } from "../shared/relative-time";
import { Segmented } from "../shared/segmented";

type Filter = "all" | "fresh" | "stale" | "outdated";

const FILTERS: Filter[] = ["all", "fresh", "stale", "outdated"];

const HEAD_CELL =
  "py-2 pr-6 text-left font-mono text-[10px] font-normal uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** The columns a freshness row shows; a full or summary page row also fits. */
export type FreshnessRow = Pick<
  DocPageSummary,
  "id" | "target_path" | "page_type" | "freshness_status" | "confidence" | "model_name" | "updated_at"
>;

export interface FreshnessTableProps {
  /** Pages to render. Caller is responsible for fetching. */
  pages: FreshnessRow[];
  /**
   * Invoked when the user clicks "Regenerate" on a row. Caller wires this
   * to whichever API client is appropriate; the table only manages the
   * per-row pending UI state. Omit to hide the regenerate button.
   */
  onRegenerate?: (pageId: string) => Promise<void>;
}

function FreshnessTableRow({
  page,
  index,
  measureRef,
  hasModels,
  pending,
  onRegenerate,
}: {
  page: FreshnessRow;
  index: number;
  /** Paths wrap, so the windowing measures each row. */
  measureRef: (el: HTMLElement | null) => void;
  hasModels: boolean;
  pending: boolean;
  onRegenerate: ((id: string) => void) | undefined;
}) {
  const status = page.freshness_status as FreshnessStatus;
  return (
    <tr
      ref={measureRef}
      data-index={index}
      className="border-b border-[var(--color-table-divider)] align-top text-xs text-[var(--color-text-tertiary)] transition-colors last:border-0 hover:bg-[var(--color-bg-elevated)]"
    >
      <td className="py-2.5 pr-6">
        <PathText path={page.target_path} />
        <p className="mt-0.5">{getPageTypeLabel(page.page_type)}</p>
      </td>
      <td className="py-2.5 pr-6">
        {/* Only a page that is behind is marked. */}
        {status === "fresh" ? (
          <span className="sr-only">{statusLabel(status)}</span>
        ) : (
          <span className="text-[var(--color-text-primary)]">{statusLabel(status)}</span>
        )}
      </td>
      <td className="hidden py-2.5 pr-6 tabular-nums md:table-cell">
        {formatConfidence(page.confidence)}
      </td>
      {hasModels && (
        <td className="hidden py-2.5 pr-6 [overflow-wrap:anywhere] md:table-cell">
          {page.model_name}
        </td>
      )}
      <td
        className="hidden whitespace-nowrap py-2.5 pr-6 md:table-cell"
        title={formatDateTime(page.updated_at)}
      >
        <RelativeTime date={page.updated_at} />
      </td>
      {onRegenerate && (
        <td className="py-2 text-right">
          <Button
            size="sm"
            variant="ghost"
            disabled={pending}
            aria-label={pending ? "Regenerating" : `Regenerate ${page.target_path}`}
            onClick={() => onRegenerate(page.id)}
            className="h-6 px-2 text-xs"
          >
            {pending ? "…" : "Regenerate"}
          </Button>
        </td>
      )}
    </tr>
  );
}

export function FreshnessTable({
  pages,
  onRegenerate,
}: FreshnessTableProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const [regenerating, setRegenerating] = useState<Set<string>>(new Set());

  const counts = useMemo<Record<Filter, number>>(() => {
    let fresh = 0;
    let stale = 0;
    let outdated = 0;
    for (const p of pages) {
      if (p.freshness_status === "fresh") fresh += 1;
      else if (p.freshness_status === "stale") stale += 1;
      else if (p.freshness_status === "outdated") outdated += 1;
    }
    return { all: pages.length, fresh, stale, outdated };
  }, [pages]);

  const filtered = useMemo(() => {
    if (filter !== "all") return pages.filter((p) => p.freshness_status === filter);
    // The pages that need work lead; each group keeps the order it came in.
    const isFresh = (p: FreshnessRow) => p.freshness_status === "fresh";
    return [...pages.filter((p) => !isFresh(p)), ...pages.filter(isFresh)];
  }, [pages, filter]);

  // Pages built from the index name no model, so an all-empty column is dropped.
  const hasModels = useMemo(() => pages.some((p) => p.model_name), [pages]);

  const handleRegenerate = async (pageId: string) => {
    if (!onRegenerate) return;
    setRegenerating((prev) => new Set(prev).add(pageId));
    try {
      await onRegenerate(pageId);
    } finally {
      setRegenerating((prev) => {
        const next = new Set(prev);
        next.delete(pageId);
        return next;
      });
    }
  };

  return (
    <div className="space-y-4">
      <Segmented
        label="Filter pages"
        value={filter}
        onChange={setFilter}
        options={FILTERS.map((value) => ({
          value,
          label: value === "all" ? "All" : statusLabel(value),
          count: formatNumber(counts[value]),
        }))}
      />

      {filtered.length === 0 ? (
        <EmptyState title="No pages" description="No pages match this filter." />
      ) : (
        <VirtualizedTable<FreshnessRow>
          rows={filtered}
          rowKey={(page) => page.id}
          estimateRowHeight={56}
          aria-label="Documentation freshness"
          headerClassName="bg-[var(--color-bg-root)]"
          header={
            <tr className="border-b border-[var(--color-border-default)]">
              <th scope="col" className={HEAD_CELL}>
                Page
              </th>
              <th scope="col" className={HEAD_CELL}>
                Status
              </th>
              <th scope="col" className={cn(HEAD_CELL, "hidden md:table-cell")}>
                Confidence
              </th>
              {hasModels && (
                <th scope="col" className={cn(HEAD_CELL, "hidden md:table-cell")}>
                  Model
                </th>
              )}
              <th scope="col" className={cn(HEAD_CELL, "hidden md:table-cell")}>
                Updated
              </th>
              {onRegenerate && (
                <th scope="col">
                  <span className="sr-only">Action</span>
                </th>
              )}
            </tr>
          }
          renderRow={(page, index, measureRef) => (
            <FreshnessTableRow
              page={page}
              index={index}
              measureRef={measureRef}
              hasModels={hasModels}
              pending={regenerating.has(page.id)}
              onRegenerate={onRegenerate ? handleRegenerate : undefined}
            />
          )}
        />
      )}
    </div>
  );
}
