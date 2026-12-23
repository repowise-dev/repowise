"use client";

/**
 * Card shell for the blast-radius, breaking-change and conformance rail panels.
 * The OSS map lists lens results below the canvas instead; these stay for
 * hosts that still render a rail beside it.
 */

import { X } from "lucide-react";
import { Card } from "../../ui/card";
import { RailEyebrow } from "../rail-chip";

export interface SystemMapRailPanelProps {
  /** Small-caps panel identity, e.g. "Blast radius". */
  eyebrow: string;
  /** Optional leading glyph, already coloured by the caller. */
  icon?: React.ReactNode;
  /** One-line status under the header (counts, "not yet checked", errors). */
  summary?: React.ReactNode;
  onClear: () => void;
  /** Accessible name for the dismiss button, e.g. "Clear blast radius". */
  clearLabel: string;
  children?: React.ReactNode;
}

export function SystemMapRailPanel({
  eyebrow,
  icon,
  summary,
  onClear,
  clearLabel,
  children,
}: SystemMapRailPanelProps) {
  return (
    <Card className="overflow-hidden bg-[var(--color-bg-elevated)] text-xs text-[var(--color-text-secondary)] shadow-[var(--shadow-lg)]">
      <div className="flex items-center justify-between gap-2 border-b border-[var(--color-border-default)] px-3 py-2.5">
        <span className="inline-flex min-w-0 items-center gap-1.5">
          {icon}
          <RailEyebrow>{eyebrow}</RailEyebrow>
        </span>
        <button
          type="button"
          onClick={onClear}
          aria-label={clearLabel}
          className="inline-flex shrink-0 cursor-pointer text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]"
        >
          <X size={14} />
        </button>
      </div>

      {summary !== undefined && (
        <div className="border-b border-[var(--color-border-default)] px-3 py-2 text-[11px] text-[var(--color-text-tertiary)]">
          {summary}
        </div>
      )}

      {children}
    </Card>
  );
}
