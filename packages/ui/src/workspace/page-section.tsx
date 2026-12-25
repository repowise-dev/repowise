import type { ComponentType, ReactNode } from "react";

import { cn } from "../lib/cn";

/** A text link in a page's own ink. */
export const INK_LINK =
  "rounded-sm text-[var(--color-text-primary)] underline decoration-[var(--color-text-tertiary)] underline-offset-[3px] hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** A name that is also a link: no line until it is pointed at. */
export const NAME_LINK =
  "rounded-sm hover:underline hover:underline-offset-[3px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** A section under its icon and heading, closed by a hairline, as the workspace pages draw them. */
export function PageSection({
  icon: Icon,
  title,
  action,
  id,
  className,
  children,
}: {
  icon: ComponentType<{ className?: string; strokeWidth?: number }>;
  title: string;
  action?: ReactNode;
  id?: string | undefined;
  className?: string | undefined;
  children: ReactNode;
}) {
  return (
    <section {...(id ? { id } : {})} className={cn("min-w-0", id && "scroll-mt-24", className)}>
      <div className="flex min-h-9 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-[var(--color-border-default)] pb-2">
        <h2 className="flex items-center gap-2 text-[17px] font-semibold leading-snug text-[var(--color-text-primary)]">
          <Icon aria-hidden className="size-[18px] shrink-0 text-[var(--color-text-secondary)]" strokeWidth={1.75} />
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}
