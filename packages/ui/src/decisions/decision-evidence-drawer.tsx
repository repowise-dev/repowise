"use client";

import * as React from "react";
import { FileText, GitCommit } from "lucide-react";
import { Sheet, SheetContent, SheetTitle } from "../ui/sheet";
import { stripMarkdown } from "../lib/format";
import { VerificationBadge } from "./verification-badge";
import {
  decisionSourceLabel,
  type DecisionEvidence,
} from "@repowise-dev/types/decisions";

export interface DecisionEvidenceDrawerProps {
  /** Resolved evidence rows. Caller fetches; the drawer renders. */
  evidence: DecisionEvidence[] | undefined;
  isLoading?: boolean;
  error?: unknown;
  open: boolean;
  onClose: () => void;
  decisionTitle?: string;
  /** Where an evidence row's file reference leads. Without it the location is plain text. */
  fileHref?: ((path: string, line?: number | null) => string) | undefined;
}

/**
 * Right-side drawer listing every evidence row backing a decision, each tagged
 * with its verification tier. Makes the anti-hallucination grounding visible:
 * users can see the exact source quote and where it came from.
 */
export function DecisionEvidenceDrawer({
  evidence,
  isLoading,
  error,
  open,
  onClose,
  decisionTitle,
  fileHref,
}: DecisionEvidenceDrawerProps) {
  // Defensive sort: API returns source_rank desc, but don't rely on it.
  const sorted = React.useMemo(
    () => (evidence ? [...evidence].sort((a, b) => b.source_rank - a.source_rank) : undefined),
    [evidence],
  );

  return (
    <Sheet open={open} onOpenChange={(o) => (!o ? onClose() : undefined)}>
      <SheetContent
        side="right"
        closeLabel="Close evidence drawer"
        className="w-full md:max-w-[680px]"
        aria-describedby={undefined}
      >
        <header className="border-b border-[var(--color-border-default)] py-4 pl-5 pr-14">
          <p className="font-mono text-caption uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            Evidence
          </p>
          <SheetTitle className="mt-1.5 break-words text-base font-medium leading-snug">
            {decisionTitle ? stripMarkdown(decisionTitle) : "Decision evidence"}
          </SheetTitle>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5">
          {isLoading && (
            <p className="py-8 text-center text-sm text-[var(--color-text-tertiary)]">
              Loading evidence…
            </p>
          )}
          {!isLoading && Boolean(error) && (
            <p className="py-8 text-center text-sm text-[var(--color-outdated)]">
              Couldn&apos;t load evidence.
            </p>
          )}
          {!isLoading && !error && sorted && sorted.length === 0 && (
            <p className="py-8 text-center text-sm text-[var(--color-text-tertiary)]">
              No evidence rows recorded for this decision.
            </p>
          )}
          {!isLoading && !error && sorted && sorted.length > 0 && (
            <ul className="divide-y divide-[var(--color-border-default)]">
              {sorted.map((row, i) => (
                <EvidenceRow key={row.id} row={row} isPrimary={i === 0} fileHref={fileHref} />
              ))}
            </ul>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function EvidenceRow({
  row,
  isPrimary,
  fileHref,
}: {
  row: DecisionEvidence;
  isPrimary?: boolean;
  fileHref?: DecisionEvidenceDrawerProps["fileHref"];
}) {
  return (
    <li className="py-4">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <VerificationBadge verification={row.verification} />
        <span className="text-xs text-[var(--color-text-secondary)]">
          {decisionSourceLabel(row.source)}
        </span>
        {isPrimary ? (
          <span
            className="text-xs font-medium text-[var(--color-text-primary)]"
            title="The most-trusted source backing this decision. Its quote provides the headline fields. Higher rank = more trusted source type."
          >
            primary source
          </span>
        ) : (
          <span
            className="text-caption text-[var(--color-text-tertiary)]"
            title="Source-type trust rank. Higher ranks are more trusted; the top-ranked row is the primary source."
          >
            rank {row.source_rank}
          </span>
        )}
        <span className="ml-auto text-caption tabular-nums text-[var(--color-text-tertiary)]">
          {Math.round(row.confidence * 100)}% confidence
        </span>
      </div>

      <blockquote className="border-l border-[var(--color-border-default)] pl-3 font-mono text-xs leading-relaxed text-[var(--color-text-primary)] whitespace-pre-wrap [overflow-wrap:anywhere]">
        {row.source_quote}
      </blockquote>

      {(row.evidence_file || row.evidence_commit) && (
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
          {row.evidence_file &&
            (fileHref ? (
              <a
                href={fileHref(row.evidence_file, row.evidence_line)}
                className="inline-flex min-w-0 items-center gap-1 font-mono [overflow-wrap:anywhere] hover:text-[var(--color-text-primary)] hover:underline"
              >
                <FileText className="h-3 w-3" aria-hidden />
                {row.evidence_file}
                {row.evidence_line != null && `:${row.evidence_line}`}
              </a>
            ) : (
              <span className="inline-flex min-w-0 items-center gap-1 font-mono [overflow-wrap:anywhere]">
                <FileText className="h-3 w-3" aria-hidden />
                {row.evidence_file}
                {row.evidence_line != null && `:${row.evidence_line}`}
              </span>
            ))}
          {row.evidence_commit && (
            <span className="inline-flex min-w-0 items-center gap-1 font-mono [overflow-wrap:anywhere]">
              <GitCommit className="h-3 w-3" aria-hidden />
              {row.evidence_commit.slice(0, 8)}
            </span>
          )}
        </div>
      )}
    </li>
  );
}
