"use client";

import { useState, type ElementType } from "react";

import { INK_LINK, NAME_LINK } from "./page-section";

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

/** Work that spanned repositories: what it did, and each repository's changes in it. */
export function SharedWorkList({
  items,
  show = 4,
  moreLabel,
  LinkComponent,
}: {
  items: readonly SharedWorkItem[];
  /** How many are open at first. */
  show?: number;
  moreLabel: (hidden: number) => string;
  LinkComponent?: ElementType | undefined;
}) {
  const [all, setAll] = useState(false);
  const Link = LinkComponent ?? "a";
  // One more row costs no more room than the button that hides it.
  const cut = all || items.length <= show + 1 ? items.length : show;
  return (
    <>
      <ul className="m-0 list-none p-0">
        {items.slice(0, cut).map((item, i) => (
          <li key={i} className="border-b border-[var(--color-border-default)] py-3">
            <h3 className="text-[15px] font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
              {item.title}
            </h3>
            <p className="mt-0.5 text-[13.5px] leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
              {item.detail}
            </p>
            <p className="mt-1 flex flex-wrap gap-x-3.5 gap-y-0.5 text-xs text-[var(--color-text-secondary)]">
              {item.repos.map((repo) => (
                <span key={repo.name} className="inline-flex flex-wrap gap-x-1.5 [overflow-wrap:anywhere]">
                  {repo.href ? (
                    <Link href={repo.href} className={`${NAME_LINK} text-[var(--color-text-primary)]`}>
                      {repo.name}
                    </Link>
                  ) : (
                    <span className="text-[var(--color-text-primary)]">{repo.name}</span>
                  )}
                  {repo.changes.map((c) =>
                    c.href ? (
                      <Link key={c.id} href={c.href} title={c.title} className={NAME_LINK}>
                        {c.label}
                      </Link>
                    ) : (
                      <span key={c.id} title={c.title}>
                        {c.label}
                      </span>
                    ),
                  )}
                </span>
              ))}
            </p>
          </li>
        ))}
      </ul>
      {cut < items.length && (
        <button type="button" onClick={() => setAll(true)} className={`${INK_LINK} mt-2.5 text-[13px]`}>
          {moreLabel(items.length - cut)}
        </button>
      )}
    </>
  );
}
