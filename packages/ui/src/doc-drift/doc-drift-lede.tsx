/**
 * The Doc drift page's opening read: how many references, in how many
 * documents, and what the check covers.
 *
 * The coverage sentence is not optional. Most references in a real tree
 * cannot be checked, so a bare count claims a coverage the detector does not
 * have. The filter carries the split by kind, so nothing here repeats it.
 */

import type { DocDriftSummary } from "@repowise-dev/types/doc-drift";

import { DEFAULT_DOC_DRIFT_LABELS, type DocDriftLabels } from "./doc-drift-labels";

export interface DocDriftLedeProps {
  summary: DocDriftSummary;
  /** Rows on screen, when fewer than the summary counts. */
  shownCount?: number;
  truncated?: boolean;
  /** What `shownCount` is out of, when not the summary's own total. */
  total?: number;
  labels?: Partial<DocDriftLabels> | undefined;
}

export function DocDriftLede({
  summary,
  shownCount,
  truncated = false,
  total = summary.findings_total,
  labels,
}: DocDriftLedeProps) {
  const l = { ...DEFAULT_DOC_DRIFT_LABELS, ...labels };
  const sentences = [
    l.coverage,
    l.caution,
    summary.new_since_last_update ? l.newSinceUpdate(summary.new_since_last_update) : null,
    truncated && shownCount != null ? l.showing(shownCount, total) : null,
  ].filter(Boolean);

  return (
    <header className="flex flex-col gap-2">
      <h2 className="text-[22px] font-semibold leading-snug tracking-tight text-[var(--color-text-primary)] [text-wrap:balance]">
        {l.summary(summary.findings_total, summary.documents)}
      </h2>
      <p className="max-w-[72ch] text-[15px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {sentences.join(" ")}
      </p>
    </header>
  );
}
