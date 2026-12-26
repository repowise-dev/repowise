import type { ReactNode } from "react";

/** `titleClassName` for an `AdaptivePanel` whose title is a {@link SheetHeading}. */
export const SHEET_HEADING_CLASS = "mt-0.5 flex min-w-0 flex-col gap-0.5";

/** A sheet's title: the name in full, with its path in one small line under it. */
export function SheetHeading({ name, detail }: { name: string; detail?: ReactNode }) {
  return (
    <>
      <span className="block text-[18px] font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
        {name}
      </span>
      {detail ? (
        <span className="block font-mono text-xs font-normal leading-snug text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
          {detail}
        </span>
      ) : null}
    </>
  );
}

/** A section inside a sheet or a detail body: a quiet heading over its rows. */
export function DetailSection({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <section className="min-w-0 space-y-2">
      <h2 className="text-xs font-medium text-[var(--color-text-secondary)]">{title}</h2>
      {children}
    </section>
  );
}
