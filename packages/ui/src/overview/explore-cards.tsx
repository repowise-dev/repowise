import * as React from "react";
import { CopyLine } from "../settings/settings-primitives";
import type { ExploreEntry } from "./explore-list";

export interface ExploreCard {
  key: string;
  label: string;
  /** One live figure. Omitted when the payload has none for this door. */
  value?: string;
  /** What the figure counts, or what the page holds when there is no figure. */
  caption: string;
  /** A command that fills the page, shown with a copy button. */
  command?: string;
  href: string;
}

export interface ExploreCardsProps {
  cards: ExploreCard[];
  /** Further doors, shown as one quiet line of links under the cards. */
  more?: ExploreEntry[];
  /** Label before the further doors. */
  moreLabel?: string;
  /** What a card's command is, for its copy button's accessible name. */
  commandLabel?: string;
  LinkComponent?: React.ElementType | undefined;
}

/**
 * The main pages as compact rows of doors, each with one figure and the words
 * that make it a verdict ("972 of 7,747 files are hotspots"), on hairlines
 * rather than boxed cards so they read under the work above them. A row with
 * a command keeps the copy button outside the link.
 */
export function ExploreCards({
  cards,
  more = [],
  moreLabel = "Also",
  commandLabel = "the command",
  LinkComponent,
}: ExploreCardsProps) {
  const A = LinkComponent ?? "a";
  if (cards.length === 0 && more.length === 0) return null;
  return (
    <div className="flex flex-col">
      <ul className="m-0 grid list-none grid-cols-1 gap-x-8 p-0 sm:grid-cols-2 lg:grid-cols-3">
        {cards.map((c) => (
          <li key={c.key} className="group flex min-w-0 flex-col border-t border-[var(--color-border-default)]">
            <A
              href={c.href}
              className="flex flex-1 flex-col gap-1 rounded-sm py-3 no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
            >
              <span className="flex items-center gap-1.5 text-xs font-medium text-[var(--color-text-secondary)] group-hover:text-[var(--color-text-primary)]">
                {c.label}
                <span aria-hidden className="text-[var(--color-text-tertiary)] transition-transform group-hover:translate-x-0.5">
                  →
                </span>
              </span>
              <span className="break-words text-sm text-[var(--color-text-primary)] [text-wrap:pretty]">
                {c.value && (
                  <>
                    <b className="font-mono font-medium tabular-nums">{c.value}</b>{" "}
                  </>
                )}
                <span className={c.value ? "" : "text-[var(--color-text-secondary)]"}>{c.caption}</span>
              </span>
            </A>
            {c.command && (
              <div className="pb-3">
                <CopyLine value={c.command} copyLabel={commandLabel} />
              </div>
            )}
          </li>
        ))}
      </ul>
      {more.length > 0 && (
        <p className="m-0 flex flex-wrap items-baseline gap-x-4 gap-y-1 border-t border-[var(--color-border-default)] pt-3 text-xs text-[var(--color-text-tertiary)]">
          <span>{moreLabel}</span>
          {more.map((e) => (
            <A
              key={e.key}
              href={e.href}
              title={e.description}
              className="font-medium text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] hover:underline"
            >
              {e.label}
            </A>
          ))}
        </p>
      )}
    </div>
  );
}
