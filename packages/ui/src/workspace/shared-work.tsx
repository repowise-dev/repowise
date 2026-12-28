"use client";

import { useId, useState, type ElementType } from "react";
import { ChevronRight } from "lucide-react";

import { ACTION_LINK } from "../shared/link-styles";
import { NAME_LINK } from "./page-section";

export interface SharedWorkChange {
  id: string;
  /** As its forge names it, or a short id. */
  label: string;
  title: string;
  href: string | null;
}

export interface SharedWorkItem {
  title: string;
  detail: string;
  repos: { name: string; href: string | null; changes: SharedWorkChange[] }[];
}

const FOCUS =
  "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** Work that spanned repositories, a line each with its changes; what it did opens on the line. */
export function SharedWorkList({
  items,
  show = 3,
  moreLabel,
  LinkComponent,
}: {
  items: readonly SharedWorkItem[];
  /** How many are listed at first. */
  show?: number;
  moreLabel: (hidden: number) => string;
  LinkComponent?: ElementType | undefined;
}) {
  const [all, setAll] = useState(false);
  const cut = all ? items.length : Math.min(show, items.length);
  return (
    <div className="flex flex-col gap-3">
      <ul className="m-0 ml-5 flex list-disc flex-col gap-1 p-0 text-[var(--color-text-secondary)]">
        {items.slice(0, cut).map((item, i) => (
          <WorkItem key={i} item={item} Link={LinkComponent ?? "a"} />
        ))}
      </ul>
      {cut < items.length && (
        <button type="button" onClick={() => setAll(true)} className={`self-start text-xs ${FOCUS} ${ACTION_LINK}`}>
          {moreLabel(items.length - cut)}
        </button>
      )}
    </div>
  );
}

function WorkItem({ item, Link }: { item: SharedWorkItem; Link: ElementType }) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  return (
    <li className="text-sm leading-relaxed [overflow-wrap:anywhere]">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={detailId}
        onClick={() => setOpen((v) => !v)}
        // Top, not baseline: on a wrapped title the bullet stays on its first line.
        className={`mr-2 cursor-pointer text-left align-top hover:text-[var(--color-text-primary)] ${FOCUS}`}
      >
        {item.title}
        <ChevronRight
          aria-hidden
          className={`ml-1 inline size-3 text-[var(--color-text-tertiary)] transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        />
      </button>
      <span className="inline-flex flex-wrap gap-x-3 text-xs text-[var(--color-text-tertiary)]">
        {item.repos.map((repo) => (
          <span key={repo.name} className="inline-flex flex-wrap gap-x-1.5">
            {repo.href ? (
              <Link href={repo.href} className={NAME_LINK}>
                {repo.name}
              </Link>
            ) : (
              <span>{repo.name}</span>
            )}
            {repo.changes.map((c) =>
              c.href ? (
                <Link key={c.id} href={c.href} title={c.title} className={`${NAME_LINK} font-mono`}>
                  {c.label}
                </Link>
              ) : (
                <span key={c.id} title={c.title} className="font-mono">
                  {c.label}
                </span>
              ),
            )}
          </span>
        ))}
      </span>
      <p id={detailId} hidden={!open} className="m-0 max-w-[80ch] pb-1 text-xs leading-relaxed text-[var(--color-text-secondary)]">
        {item.detail}
      </p>
    </li>
  );
}
