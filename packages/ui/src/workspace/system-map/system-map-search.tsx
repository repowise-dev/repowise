"use client";

/**
 * The page's search: one combobox, results grouped as services, systems and
 * routes. Arrow keys move through every result, Enter picks, Escape clears
 * then leaves. The page focuses it with `/` or Ctrl/Cmd+K through the ref.
 */

import { useId, useState, type RefObject } from "react";
import { Search } from "lucide-react";
import type { SystemPageCopy } from "./page-copy";
import { SEARCH_MIN_CHARS, type SearchHit } from "./search-index";
import type { MapSearch } from "./use-system-map-search";
import { FIELD_CLASS } from "../../ui/input";
import { cn } from "../../lib/cn";

type SearchCopy = Pick<
  SystemPageCopy,
  "searchLabel" | "searchServices" | "searchGroups" | "searchRoutes" | "searchNone" | "searchRoutesLoading" | "routeCallers" | "routeProvider" | "routeFile" | "partCount"
>;

export interface SystemMapSearchProps {
  search: MapSearch;
  inputRef: RefObject<HTMLInputElement | null>;
  copy: SearchCopy;
  /** Display name of a service id, for route hits. */
  name: (serviceId: string) => string;
}

const SECTIONS: { kind: SearchHit["kind"]; title: (c: SearchCopy) => string }[] = [
  { kind: "service", title: (c) => c.searchServices },
  { kind: "group", title: (c) => c.searchGroups },
  { kind: "route", title: (c) => c.searchRoutes },
];

function hitDetail(hit: SearchHit, copy: SearchCopy, name: (id: string) => string): string {
  if (hit.kind === "service") return hit.detail;
  if (hit.kind === "group") return copy.partCount(hit.parts);
  const ends = hit.consumer ? copy.routeCallers(name(hit.consumer), hit.otherConsumers) : copy.routeProvider(name(hit.provider));
  return hit.matchedFile ? copy.routeFile(ends, hit.matchedFile) : ends;
}

export function SystemMapSearch({ search, inputRef, copy, name }: SystemMapSearchProps) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const shown = open && search.query.trim().length >= SEARCH_MIN_CHARS;
  const optionId = (i: number) => `${listId}-o${i}`;
  const activeHit = search.hits[search.active];

  return (
    <div className="relative w-full min-w-0 max-w-[480px]" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setOpen(false)}>
      <Search aria-hidden className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-tertiary)]" />
      <input
        ref={inputRef}
        type="search"
        role="combobox"
        aria-label={copy.searchLabel}
        aria-expanded={shown}
        aria-controls={shown ? listId : undefined}
        aria-autocomplete="list"
        aria-activedescendant={shown && activeHit ? optionId(search.active) : undefined}
        placeholder={copy.searchLabel}
        value={search.query}
        onChange={(e) => {
          search.setQuery(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={search.onKeyDown}
        className={cn(FIELD_CLASS, "h-10 w-full pl-9 pr-3 text-[15px]")}
      />
      {shown && <SearchResults id={listId} optionId={optionId} search={search} copy={copy} name={name} />}
    </div>
  );
}

interface SearchResultsProps {
  id: string;
  optionId: (index: number) => string;
  search: MapSearch;
  copy: SearchCopy;
  name: (serviceId: string) => string;
}

/** The listbox: hits grouped by section, each an option the arrows highlight. */
function SearchResults({ id, optionId, search, copy, name }: SearchResultsProps) {
  const status = search.hits.length === 0 ? (search.routesLoading ? copy.searchRoutesLoading : copy.searchNone) : null;
  return (
    <div
      id={id}
      role="listbox"
      aria-label={copy.searchLabel}
      className="absolute left-0 top-full z-[var(--z-dropdown)] mt-1 max-h-96 w-full overflow-y-auto rounded-md border border-[var(--color-border-default)] bg-[var(--color-bg-elevated)] p-1 shadow-lg shadow-black/20"
    >
      {status && <p className="px-2 py-1.5 text-xs text-[var(--color-text-secondary)]">{status}</p>}
      {SECTIONS.map(({ kind, title }) => {
        const rows = search.hits.map((hit, i) => ({ hit, i })).filter(({ hit }) => hit.kind === kind);
        if (rows.length === 0) return null;
        return (
          <div key={kind} role="group" aria-label={title(copy)}>
            <p aria-hidden className="px-2 pb-0.5 pt-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-secondary)]">
              {title(copy)}
            </p>
            {rows.map(({ hit, i }) => (
              <div
                key={`${hit.kind}:${hit.id}`}
                id={optionId(i)}
                role="option"
                aria-selected={i === search.active}
                // Keeps focus in the input, so the pick does not blur and close the list first.
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => search.pick(hit)}
                className={`flex cursor-pointer flex-col rounded px-2 py-1 ${i === search.active ? "bg-[var(--color-bg-inset)]" : "hover:bg-[var(--color-bg-inset)]"}`}
              >
                <span className={`truncate text-[var(--color-text-primary)] ${hit.kind === "route" ? "font-mono text-xs" : "text-[15px]"}`}>{hit.label}</span>
                {/* A repository that is one service would say its name twice. */}
                {hitDetail(hit, copy, name) !== hit.label && (
                  <span className="truncate text-xs text-[var(--color-text-secondary)]">{hitDetail(hit, copy, name)}</span>
                )}
              </div>
            ))}
          </div>
        );
      })}
      {!status && search.routesLoading && (
        <p className="px-2 py-1 text-xs text-[var(--color-text-secondary)]">{copy.searchRoutesLoading}</p>
      )}
    </div>
  );
}
