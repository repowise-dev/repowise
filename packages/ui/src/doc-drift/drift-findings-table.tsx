"use client";

/**
 * The findings, grouped by document: one plain sentence each.
 *
 * The document leads because it is the file the reader opens. Naming the
 * target first would read as a list of broken code files, the opposite of what
 * a finding says. Nothing is cut: a long path wraps after a slash.
 *
 * A row opens the detail panel rather than navigating, since the evidence that
 * makes a finding actionable does not fit in a row.
 */

import type { ReactNode } from "react";
import type { DocDriftFinding } from "@repowise-dev/types/doc-drift";

import { FilePath } from "../shared/file-path";
import { formatNumber } from "../lib/format";
import {
  DEFAULT_DOC_DRIFT_LABELS,
  describeFinding,
  findingNotes,
  type DocDriftLabels,
} from "./doc-drift-labels";
import { DriftName, FindingSentence } from "./finding-sentence";
import { FixWithAi } from "./fix-with-ai";
import { groupByDocument } from "./group-by-document";
import { QUIET_LINK } from "./router-anchor";

export interface DriftFindingsTableProps {
  findings: DocDriftFinding[];
  /** Open one finding's detail. */
  onSelect: (finding: DocDriftFinding) => void;
  /** Hand one finding to an agent, from the row itself. */
  onPrompt: (finding: DocDriftFinding) => void;
  /** Which row the open panel is describing. */
  selectedId?: string | null | undefined;
  /** Reset the filters. */
  onClearFilters?: () => void;
  /** Says which slice is empty, e.g. one document. */
  emptyScope?: ReactNode;
  labels?: Partial<DocDriftLabels> | undefined;
}

export function DriftFindingsTable({
  findings,
  onSelect,
  onPrompt,
  selectedId,
  onClearFilters,
  emptyScope,
  labels,
}: DriftFindingsTableProps) {
  const l = { ...DEFAULT_DOC_DRIFT_LABELS, ...labels };

  if (findings.length === 0) {
    return (
      <div className="flex flex-col items-start gap-2 text-[15px] leading-relaxed text-[var(--color-text-secondary)]">
        <h2 className="text-[22px] font-semibold leading-snug tracking-tight text-[var(--color-text-primary)]">
          {l.nothingHere}
        </h2>
        <p className="max-w-[72ch] [text-wrap:pretty]">
          {emptyScope} {l.coverage}
        </p>
        {onClearFilters && (
          <button type="button" onClick={onClearFilters} className={QUIET_LINK}>
            {l.showAll}
          </button>
        )}
      </div>
    );
  }

  // Documents by path, rows by line: the order they are read in.
  const groups = groupByDocument(
    findings,
    (f) => f.file_path,
    (f) => f.line_number,
  ).sort((a, b) => a.document.localeCompare(b.document));

  return (
    <div className="flex flex-col">
      {groups.map((group) => (
        <section
          key={group.document}
          aria-label={group.document}
          className="border-t border-[var(--color-border-default)] py-5"
        >
          <header className="flex items-baseline justify-between gap-4">
            <h3 className="min-w-0 text-[var(--color-text-primary)]">
              <FilePath path={group.document} mode="full" className="text-[13px]" />
            </h3>
            {/* The list below already announces its length. */}
            <span aria-hidden className="shrink-0 text-xs tabular-nums text-[var(--color-text-tertiary)]">
              {formatNumber(group.items.length)}
            </span>
          </header>
          <ul className="mt-2 flex flex-col">
            {group.items.map((finding) => (
              <FindingRow
                key={finding.id}
                finding={finding}
                labels={l}
                selected={finding.id === selectedId}
                onSelect={onSelect}
                onPrompt={onPrompt}
              />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function FindingRow({
  finding,
  labels: l,
  selected,
  onSelect,
  onPrompt,
}: {
  finding: DocDriftFinding;
  labels: DocDriftLabels;
  selected: boolean;
  onSelect: (finding: DocDriftFinding) => void;
  onPrompt: (finding: DocDriftFinding) => void;
}) {
  const { suggestion } = describeFinding(finding);
  const notes = findingNotes(finding, l);
  return (
    <li
      data-selected={selected}
      className="group/row -mx-2 flex items-baseline gap-4 rounded-md px-2 transition-colors hover:bg-[var(--color-bg-elevated)] data-[selected=true]:bg-[var(--color-bg-elevated)]"
    >
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => onSelect(finding)}
        className="min-w-0 flex-1 rounded-md py-1.5 text-left text-[15px] leading-relaxed text-[var(--color-text-secondary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] sm:grid sm:grid-cols-[5.5rem_minmax(0,1fr)]"
      >
        <span className="tabular-nums text-[var(--color-text-primary)]">
          {l.line(finding.line_number)}{" "}
        </span>
        <span>
          <FindingSentence finding={finding} labels={l} />
          {notes.length > 0 ? (
            <span className="text-xs text-[var(--color-text-tertiary)]"> ({notes.join(", ")})</span>
          ) : null}
          {suggestion ? (
            <span className="block text-xs leading-relaxed text-[var(--color-text-tertiary)]">
              {l.likelyNow} <DriftName small>{suggestion}</DriftName>
            </span>
          ) : null}
        </span>
      </button>
      {/* Without hover there is no quiet way to repeat it per row, so touch
          reaches it one tap away, in the panel the row opens. */}
      <FixWithAi
        label={l.fixOne}
        ariaLabel={l.fixOneNamed(finding.file_path, finding.line_number)}
        onClick={() => onPrompt(finding)}
        className="opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 group-data-[selected=true]/row:opacity-100 [@media(hover:none)]:hidden"
      />
    </li>
  );
}
