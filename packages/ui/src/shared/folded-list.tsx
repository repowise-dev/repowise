"use client";

import { Children, useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { ACTION_LINK } from "./link-styles";

export interface FoldedListProps {
  /** The rows, each an `<li>` with a key. */
  children: ReactNode;
  /** Rows shown before "Show all". */
  limit?: number;
  /** The real count, when the server sent only part of the list. */
  total?: number | undefined;
  /** Without the hairlines, for lines inside a row that already has one. */
  plain?: boolean;
  className?: string;
}

/** Hairline rows that fold past `limit`, and say how many exist beyond the ones sent. */
export function FoldedList({ children, limit = 10, total, plain = false, className }: FoldedListProps) {
  const [open, setOpen] = useState(false);
  const rows = Children.toArray(children);
  const foldable = rows.length > limit;
  const shown = open ? rows : rows.slice(0, limit);
  const all = Math.max(total ?? 0, rows.length);
  const partial = all > rows.length;
  const more = partial
    ? `Show ${formatNumber(rows.length)} of ${formatNumber(all)}`
    : `Show all ${formatNumber(all)}`;

  return (
    <div className={cn("min-w-0", className)}>
      <ul className={plain ? undefined : "divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]"}>
        {shown}
      </ul>
      {foldable ? (
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
          className={cn(
            "mt-3 rounded text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
            ACTION_LINK,
          )}
        >
          {open ? "Show fewer" : more}
        </button>
      ) : null}
      {partial && (open || !foldable) ? (
        <p className="mt-2 text-xs tabular-nums text-[var(--color-text-tertiary)]">
          {`${formatNumber(rows.length)} of ${formatNumber(all)} listed`}
        </p>
      ) : null}
    </div>
  );
}
