"use client";

/** The small pieces every section of the review page is made of. */

import { Fragment, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ChevronRight, RotateCw } from "lucide-react";
import { cn } from "../lib/cn";
import { splitPath } from "../lib/path-parts";
import { healthMark } from "../health/tokens";
import { ACTION_LINK, INLINE_LINK } from "../shared/link-styles";
import { CopyPathButton } from "../shared/file-path";
import { isWeak, type FileMarks } from "./blast-map-model";

export type Href = ((path: string) => string) | undefined;

export const FOCUS = "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";
/** A quiet action in the page's flow: "Show tests", "Close", "Show all 12". */
export const ACTION = cn("text-xs max-sm:min-h-10", ACTION_LINK, FOCUS);
export const SMALL = "text-xs leading-[1.6] text-[var(--color-text-secondary)]";
export const DIM = "text-[var(--color-text-tertiary)]";
export const INK = "text-[var(--color-text-primary)]";
/** A section of the page: a hairline above, room around, never a box. */
export const SECTION = "border-t border-[var(--color-border-default)] py-7";
export const H2 = "text-[22px] font-semibold leading-[1.3] tracking-[-0.01em] text-[var(--color-text-primary)]";
export const H3 = "text-[15px] font-medium text-[var(--color-text-primary)]";
export const BODY = "text-[15px] leading-normal text-[var(--color-text-secondary)]";

/** A path or a name that may wrap after `/` and `_`, so it is never cut. Copying it stays clean. */
export function NameBreaks({ text }: { text: string }) {
  return (text.match(/[^/_]*[/_]+|[^/_]+$/g) ?? []).map((part, i) => (
    <Fragment key={i}>
      {part}
      <wbr />
    </Fragment>
  ));
}

/**
 * A list cut to its first rows. The button that shows the rest goes away with
 * the click, so focus moves to the first row it showed, never to the page.
 */
export function useShowAll<T extends HTMLElement>(first: number) {
  const list = useRef<T>(null);
  const [all, setAll] = useState(false);
  useEffect(() => {
    const row = all ? list.current?.children[first] : undefined;
    if (!(row instanceof HTMLElement)) return;
    const link = row.querySelector<HTMLElement>("a[href], button");
    if (!link) row.tabIndex = -1;
    (link ?? row).focus();
  }, [all, first]);
  return { all, showAll: () => setAll(true), list };
}

/** A file: its name, linked when the host has a page for it, then the folder, quieter. It wraps, never cuts. */
export function PathRef({
  path,
  href,
  nameOnly = false,
  copyable = false,
}: {
  path: string;
  href: string | undefined;
  /** Under a folder heading the folder is already said. */
  nameOnly?: boolean | undefined;
  copyable?: boolean;
}) {
  const { dir, name } = splitPath(path);
  return (
    <span className="min-w-0 font-mono text-xs leading-[1.55] [overflow-wrap:anywhere]" data-path={path}>
      {href ? (
        <a href={href} aria-label={path} className={cn(INLINE_LINK, FOCUS)}>
          <NameBreaks text={name} />
        </a>
      ) : (
        <span className={INK}>
          <NameBreaks text={name} />
        </span>
      )}
      {!nameOnly && dir && (
        <>
          {" "}
          <span className={cn("font-sans", DIM)}>
            <NameBreaks text={dir} />
          </span>
        </>
      )}
      {copyable && <CopyPathButton text={path} label="Copy path" copiedLabel="Copied" />}
    </span>
  );
}

/** A file's health in words, red only when it is poor. */
export function HealthText({ m }: { m: Pick<FileMarks, "healthScore" | "notIndexed"> }) {
  if (m.healthScore === null) return <span className={DIM}>{m.notIndexed ? "New, not scored" : "Not scored"}</span>;
  const mark = healthMark(m.healthScore);
  const poor = isWeak(m as FileMarks);
  return (
    <span className={cn("whitespace-nowrap tabular-nums", poor && "text-[var(--color-error)]")} title={`Health ${mark.value} of 10`}>
      <span className="sr-only">Health </span>
      {mark.value} {mark.label}
    </span>
  );
}

/** A signal as quiet text: no fill and no box, so a dense row stays readable. */
export const CHIP = "inline-flex items-center gap-1 whitespace-nowrap text-xs text-[var(--color-text-tertiary)]";

/** A file's signals as one trailing line of words; a file with none shows nothing. */
export function SignalChips({ m, extra }: { m: FileMarks; extra?: ReactNode }) {
  return (
    <span className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-[var(--color-text-secondary)] sm:justify-end">
      {extra}
      {m.notIndexed && (
        <span className={CHIP} title="Added since the last index run: no graph, health or owner yet">
          new, not indexed yet
        </span>
      )}
      {isWeak(m) && <HealthText m={m} />}
      {m.isHotspot && (
        <span className={CHIP} title="Among the files with the most recent commits">
          <RotateCw className="h-3 w-3" aria-hidden />
          changed often
        </span>
      )}
      {m.untested && (
        <span className={CHIP} title="No coverage row, test import or named test reaches it">
          <span className="h-2 w-2 rounded-full border-[1.5px] border-[var(--color-warning)]" aria-hidden />
          no test found
        </span>
      )}
    </span>
  );
}

/** Evidence at the foot of the page, folded: a hairline, the title, its count beside it. */
export function Fold({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <section className="border-t border-[var(--color-border-default)]">
      <h3>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? id : undefined}
          onClick={() => setOpen((v) => !v)}
          className={cn("flex w-full items-baseline gap-2 py-3.5 text-left", H3, FOCUS)}
        >
          <ChevronRight
            className={cn("h-3.5 w-3.5 shrink-0 self-center transition-transform motion-reduce:transition-none", DIM, open && "rotate-90")}
            aria-hidden
          />
          <span>
            {title} <span className={cn("ml-1 text-xs font-normal tabular-nums", DIM)}>{hint}</span>
          </span>
        </button>
      </h3>
      {open && (
        <div id={id} className="pb-5 pl-[22px] max-sm:pl-0">
          {children}
        </div>
      )}
    </section>
  );
}
