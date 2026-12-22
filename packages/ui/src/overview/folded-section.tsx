"use client";

import * as React from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "../lib/cn";

export interface FoldedSectionProps {
  id?: string | undefined;
  title: string;
  hint?: React.ReactNode;
  defaultOpen: boolean;
  flush: boolean;
  className?: string | undefined;
  body: React.ReactNode;
}

/**
 * OverviewSection's folding form: an `<h2>` holding a disclosure button, never
 * a heading inside `<summary>`. A summary is a button, and screen readers drop
 * a heading inside it from heading navigation, which hid "Do next" and the
 * findings inventory from anyone jumping by heading.
 *
 * The body stays in the document while folded, as `<details>` kept it: the
 * server render carries it, and after hydration it is `hidden="until-found"`,
 * so the browser's find-in-page still reaches it and opens the section.
 * `data-open` on the `group/section` element is the hook for content that
 * shows only while folded (`group-data-[open=false]/section:...`).
 */
export function FoldedSection({ id, title, hint, defaultOpen, flush, className, body }: FoldedSectionProps) {
  const [open, setOpen] = React.useState(defaultOpen);
  const bodyId = React.useId();
  const hintId = React.useId();
  const bodyRef = React.useRef<HTMLDivElement>(null);
  // `until-found` is set here rather than as a prop: React renders `hidden`
  // as a boolean, and the find-in-page match arrives as a DOM event.
  React.useEffect(() => {
    const el = bodyRef.current;
    if (!el || open) return;
    el.setAttribute("hidden", "until-found");
    const reveal = () => setOpen(true);
    el.addEventListener("beforematch", reveal);
    return () => el.removeEventListener("beforematch", reveal);
  }, [open]);
  // A deep link to a folded section (`#do-next`) opens it rather than landing
  // on a heading with nothing under it.
  React.useEffect(() => {
    if (!id || typeof window === "undefined") return;
    const openOnHash = () => {
      if (window.location.hash === `#${id}`) setOpen(true);
    };
    openOnHash();
    window.addEventListener("hashchange", openOnHash);
    return () => window.removeEventListener("hashchange", openOnHash);
  }, [id]);

  return (
    <section
      {...(id ? { id } : {})}
      data-open={open}
      className={cn(
        "group/section flex flex-col gap-3",
        id && "scroll-mt-24",
        !flush && "border-t border-[var(--color-border-default)] pt-6 sm:pt-8",
        className,
      )}
    >
      {/* The hint sits beside the heading, not in it, so the heading's name
          stays the section's title. */}
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h2 className="m-0 min-w-0 text-base font-semibold tracking-tight text-[var(--color-text-primary)]">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={bodyId}
            // The count beside the heading is read with the toggle, as it was in the summary.
            {...(hint != null ? { "aria-describedby": hintId } : {})}
            onClick={() => setOpen((v) => !v)}
            className="flex cursor-pointer items-baseline gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            <ChevronRight
              aria-hidden
              className={cn(
                "size-3.5 shrink-0 translate-y-[1px] self-center text-[var(--color-text-tertiary)] transition-transform motion-reduce:transition-none",
                open && "rotate-90",
              )}
            />
            <span>{title}</span>
          </button>
        </h2>
        {hint != null && (
          <span id={hintId} className="ml-auto text-xs text-[var(--color-text-tertiary)]">
            {hint}
          </span>
        )}
      </div>
      <div id={bodyId} ref={bodyRef} hidden={!open}>
        <div className="flex flex-col gap-3">{body}</div>
      </div>
    </section>
  );
}
