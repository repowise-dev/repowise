"use client";

/** What the map shows, as plain words with a count: on is ink, off is faded. */

import type { ReactNode } from "react";
import { cn } from "../../lib/cn";
import { formatNumber } from "../../lib/format";
import type { FilterOptions, MapFilter } from "./connections";
import { NODE_ICON } from "./map-styles";
import { nodeKind } from "./node-kinds";
import type { SystemPageCopy } from "./page-copy";

export interface MapFiltersProps {
  options: FilterOptions;
  filter: MapFilter;
  onChange: (filter: MapFilter) => void;
  copy: SystemPageCopy;
}

function toggled<T>(set: ReadonlySet<T>, value: T): Set<T> {
  const next = new Set(set);
  if (!next.delete(value)) next.add(value);
  return next;
}

export function MapFilters({ options, filter, onChange, copy }: MapFiltersProps) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-6 gap-y-1 text-xs">
      <Group label={copy.showKinds}>
        {options.kinds.map(({ word, kind, count }) => {
          const Icon = nodeKind(kind).icon;
          return (
            <Toggle key={word} on={!filter.hidden.has(word)} count={count} onToggle={() => onChange({ ...filter, hidden: toggled(filter.hidden, word) })}>
              <Icon {...NODE_ICON} size={16} aria-hidden className="shrink-0" />
              {word}
            </Toggle>
          );
        })}
      </Group>
      {options.roles.length > 0 && (
        <Group label={copy.showLinks}>
          {options.roles.map(({ role, count }) => (
            <Toggle key={role} on={filter.roles.has(role)} count={count} onToggle={() => onChange({ ...filter, roles: toggled(filter.roles, role) })}>
              {copy.role(role)}
            </Toggle>
          ))}
        </Group>
      )}
    </div>
  );
}

function Group({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
      <span aria-hidden className="text-[var(--color-text-tertiary)]">
        {label}
      </span>
      {children}
    </div>
  );
}

function Toggle({ on, count, onToggle, children }: { on: boolean; count: number; onToggle: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onToggle}
      className={cn(
        "inline-flex min-h-7 cursor-pointer items-center gap-1.5 rounded-sm underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] pointer-coarse:min-h-10",
        on ? "font-semibold text-[var(--color-text-primary)]" : "text-[var(--color-text-tertiary)] [&_svg]:opacity-60",
      )}
    >
      {children}
      <span className="font-mono font-normal tabular-nums text-[var(--color-text-tertiary)]">{formatNumber(count)}</span>
    </button>
  );
}
