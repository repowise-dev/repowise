import type { ReactNode } from "react";

export interface Fact {
  label: string;
  value: ReactNode;
}

/** Labelled facts as hairline rows. Entries that are null or false are left out. */
export function FactList({ facts }: { facts: (Fact | null | undefined | false)[] }) {
  const shown = facts.filter((fact): fact is Fact => Boolean(fact));
  if (shown.length === 0) return null;
  return (
    <dl className="divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)] text-xs">
      {shown.map((fact) => (
        <div key={fact.label} className="flex items-baseline justify-between gap-6 py-2">
          <dt className="shrink-0 text-[var(--color-text-tertiary)]">{fact.label}</dt>
          <dd className="min-w-0 text-right tabular-nums text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
            {fact.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
