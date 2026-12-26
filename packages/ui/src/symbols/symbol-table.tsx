"use client";

import { type ReactNode } from "react";
import { BookOpen, GitBranch } from "lucide-react";
import { Input } from "../ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../ui/select";
import { Skeleton } from "../ui/skeleton";
import { EmptyState } from "../shared/empty-state";
import { ResultsFooter } from "../shared/results-footer";
import { MoreFilters } from "../shared/more-filters";
import { RowActions } from "../shared/row-actions";
import { VirtualizedTable } from "../shared/virtualized-table";
import { docsPagePath, filePageId } from "../shared/entity/routes";
import { FilePath } from "../shared/file-path";
import { cn } from "../lib/cn";
import { importancePercent, symbolWords } from "./symbol-words";
import type { CodeSymbol } from "@repowise-dev/types/symbols";

const KINDS = ["function", "class", "method", "interface", "variable", "module"];
const LANGUAGES = ["python", "typescript", "javascript", "go", "rust", "java", "cpp", "c"];
const VISIBILITIES = ["public", "protected", "private"];

export type SymbolSortKey = "importance" | "name" | "complexity" | "kind";

/**
 * The full filter set the server understands. Kept as a value object so
 * the wrapper owns a single piece of state and there's no chance of the
 * fetch key drifting from the rendered controls.
 */
export interface SymbolFilters {
  q: string;
  kind: string;
  language: string;
  visibility: string;
  inHotFiles: boolean;
  inEntryPoints: boolean;
  /** Only symbols a counted bug fix landed in. Symbol-level, unlike the two
   *  file-level facets above. */
  bugFixed: boolean;
  sort: SymbolSortKey;
}

export interface SymbolTableProps {
  items: CodeSymbol[];
  isLoading: boolean;
  isValidating: boolean;
  hasMore: boolean;
  /** Authoritative count from the server's paginated envelope. */
  total: number;
  filters: SymbolFilters;
  onFiltersChange: (next: SymbolFilters) => void;
  onLoadMore: () => void;
  onSelect: (sym: CodeSymbol) => void;
  repoId?: string;
  linkPrefix?: string;
  drawer?: ReactNode;
}

/** Where code health calls a method critical, bar its allowance for flat dispatch. */
const VERY_COMPLEX = 25;

const HEAD_CELL =
  "py-2 text-left font-mono text-[10px] font-normal uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** One yes/no filter. */
function FacetToggle({
  active,
  onClick,
  label,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        "rounded px-2 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
        active
          ? "bg-[var(--color-selection-wash)] text-[var(--color-text-primary)]"
          : "text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]",
      )}
    >
      {label}
    </button>
  );
}

function SymbolRow({
  sym,
  index,
  measureRef,
  prefix,
  onSelect,
}: {
  sym: CodeSymbol;
  index: number;
  /** Names and paths wrap, so the windowing measures each row. */
  measureRef: (el: HTMLElement | null) => void;
  prefix: string | undefined;
  onSelect: (sym: CodeSymbol) => void;
}) {
  return (
    <tr
      ref={measureRef}
      data-index={index}
      className="group cursor-pointer border-b border-[var(--color-table-divider)] align-top transition-colors last:border-0 hover:bg-[var(--color-bg-elevated)]"
      onClick={() => onSelect(sym)}
    >
      <td className="py-2.5 pr-6">
        {/* The row takes the pointer; this button is its keyboard and screen reader way in. */}
        <button
          type="button"
          title={sym.qualified_name || sym.name}
          className="block rounded text-left font-mono text-xs text-[var(--color-text-primary)] underline-offset-2 [overflow-wrap:anywhere] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] group-hover:underline"
        >
          {sym.name}
        </button>
        <p className="mt-0.5 text-xs text-[var(--color-text-tertiary)]">{symbolWords(sym)}</p>
        <FilePath
          path={sym.file_path}
          line={sym.start_line}
          mode="full"
          className="mt-0.5 block text-[11px] text-[var(--color-text-tertiary)] sm:hidden"
        />
      </td>
      <td className="hidden py-2.5 pr-6 font-mono text-xs text-[var(--color-text-secondary)] sm:table-cell">
        <FilePath path={sym.file_path} line={sym.start_line} fold className="flex" />
      </td>
      <td
        className={cn(
          "py-2.5 pr-6 text-right text-xs tabular-nums",
          sym.complexity_estimate >= VERY_COMPLEX
            ? "text-[var(--color-error)]"
            : "text-[var(--color-text-secondary)]",
        )}
      >
        {sym.complexity_estimate}
      </td>
      <td className="hidden py-2.5 text-right text-xs tabular-nums text-[var(--color-text-secondary)] sm:table-cell">
        {sym.importance_score != null ? importancePercent(sym.importance_score) : ""}
      </td>
      {prefix && (
        <td className="hidden w-32 py-2 pl-6 md:table-cell" onClick={(e) => e.stopPropagation()}>
          <RowActions
            className="justify-end opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100"
            actions={[
              {
                icon: GitBranch,
                label: "Graph",
                href: `${prefix}/architecture?view=files&node=${encodeURIComponent(sym.file_path)}`,
              },
              {
                icon: BookOpen,
                label: "Docs",
                href: docsPagePath(prefix, filePageId(sym.file_path)),
              },
            ]}
          />
        </td>
      )}
    </tr>
  );
}

export function SymbolTable({
  items,
  isLoading,
  isValidating,
  hasMore,
  total,
  filters,
  onFiltersChange,
  onLoadMore,
  onSelect,
  repoId,
  linkPrefix,
  drawer,
}: SymbolTableProps) {
  const prefix = linkPrefix ?? (repoId ? `/repos/${repoId}` : undefined);

  function patch(p: Partial<SymbolFilters>) {
    onFiltersChange({ ...filters, ...p });
  }

  const hiddenFilters = [
    filters.kind !== "all",
    filters.language !== "all",
    filters.visibility !== "all",
    filters.inHotFiles,
    filters.inEntryPoints,
    filters.bugFixed,
  ].filter(Boolean).length;

  return (
    <div className="space-y-4">
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <Input
            placeholder="Search symbols…"
            aria-label="Search symbols"
            value={filters.q}
            onChange={(e) => patch({ q: e.target.value })}
            className="max-w-xs"
          />
          <Select value={filters.sort} onValueChange={(v) => patch({ sort: v as SymbolSortKey })}>
            <SelectTrigger className="w-40" aria-label="Sort by">
              <SelectValue placeholder="Sort" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="importance">Importance</SelectItem>
              <SelectItem value="name">Name (A→Z)</SelectItem>
              <SelectItem value="complexity">Complexity</SelectItem>
              <SelectItem value="kind">Kind</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <MoreFilters active={hiddenFilters} label="Filter">
          <Select value={filters.kind} onValueChange={(v) => patch({ kind: v })}>
            <SelectTrigger className="w-36" aria-label="Kind">
              <SelectValue placeholder="Kind" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All kinds</SelectItem>
              {KINDS.map((k) => (
                <SelectItem key={k} value={k}>
                  {k}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filters.language} onValueChange={(v) => patch({ language: v })}>
            <SelectTrigger className="w-36" aria-label="Language">
              <SelectValue placeholder="Language" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All languages</SelectItem>
              {LANGUAGES.map((l) => (
                <SelectItem key={l} value={l}>
                  {l}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filters.visibility} onValueChange={(v) => patch({ visibility: v })}>
            <SelectTrigger className="w-36" aria-label="Visibility">
              <SelectValue placeholder="Visibility" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All visibilities</SelectItem>
              {VISIBILITIES.map((v) => (
                <SelectItem key={v} value={v}>
                  {v}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <FacetToggle
            active={filters.inHotFiles}
            onClick={() => patch({ inHotFiles: !filters.inHotFiles })}
            label="In hot files"
          />
          <FacetToggle
            active={filters.inEntryPoints}
            onClick={() => patch({ inEntryPoints: !filters.inEntryPoints })}
            label="Entry points"
          />
          <FacetToggle
            active={filters.bugFixed}
            onClick={() => patch({ bugFixed: !filters.bugFixed })}
            label="Bug-fixed"
          />
        </MoreFilters>
      </div>

      {isLoading && items.length === 0 ? (
        <div className="space-y-2">
          {Array.from({ length: 8 }).map((_, i) => (
            <Skeleton key={i} className="h-10 w-full" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <EmptyState title="No symbols found" description="Try adjusting your filters." />
      ) : (
        <div>
          <VirtualizedTable
            rows={items}
            rowKey={(sym) => sym.id}
            estimateRowHeight={56}
            aria-label="Symbols"
            className="overflow-x-auto"
            headerClassName="bg-[var(--color-bg-root)]"
            header={
              <tr className="border-b border-[var(--color-border-default)]">
                <th scope="col" className={cn(HEAD_CELL, "pr-6")}>
                  Name
                </th>
                <th scope="col" className={cn(HEAD_CELL, "hidden pr-6 sm:table-cell")}>
                  File
                </th>
                <th scope="col" className={cn(HEAD_CELL, "pr-6 text-right")}>
                  Complexity
                </th>
                <th scope="col" className={cn(HEAD_CELL, "hidden text-right sm:table-cell")}>
                  Importance
                </th>
                {prefix && (
                  <th scope="col" className="hidden w-32 md:table-cell">
                    <span className="sr-only">Links</span>
                  </th>
                )}
              </tr>
            }
            renderRow={(sym, index, measureRef) => (
              <SymbolRow
                sym={sym}
                index={index}
                measureRef={measureRef}
                prefix={prefix}
                onSelect={onSelect}
              />
            )}
          />
          <ResultsFooter
            shown={items.length}
            total={total}
            hasMore={hasMore}
            loading={isValidating}
            onLoadMore={onLoadMore}
            noun="symbols"
            className="px-0"
          />
        </div>
      )}

      {drawer}
    </div>
  );
}
