"use client";

import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { filePathOf, symbolNameOf } from "@repowise-dev/types";
import { createPortal } from "react-dom";
import { X, ArrowDown } from "lucide-react";
import { Spinner } from "../ui/spinner";
import { Button } from "../ui/button";
import { FIELD_CLASS } from "../ui/input";
import { useDebounce } from "../hooks/use-debounce";
import { cn } from "../lib/cn";
import { disambiguateBasenames } from "../lib/format";
import { FilePath } from "../shared/file-path";
import type { GraphPath, NodeSearchResult } from "@repowise-dev/types/graph";

/** The panel's words; the defaults name files, a host searching other nodes (services) names those. */
export interface PathFinderCopy {
  title: string;
  fromPlaceholder: string;
  toPlaceholder: string;
  /** Heading over the suggestions shown before anything is typed. */
  topHeading: string;
  submit: string;
  noPath: string;
  /** Heading over a found path: how many steps it has. */
  hops: (count: number) => string;
  clear: string;
  close: string;
  /** Beside a step whose link is only a guess, and what that means. */
  nameMatch: string;
  nameMatchHint: string;
}

const DEFAULT_COPY: PathFinderCopy = {
  title: "Find Path",
  fromPlaceholder: "From file...",
  toPlaceholder: "To file...",
  topHeading: "Top files by importance",
  submit: "Find Path",
  noPath: "No path found between these nodes.",
  hops: (count) => `${count} ${count === 1 ? "hop" : "hops"}`,
  clear: "Clear",
  close: "Close",
  nameMatch: "name match",
  nameMatchHint: "Matched by name, with no import or scope to confirm it.",
};

/** How a suggestion reads: a label and a short detail on the right. */
export type PathFinderOptionDescriber = (r: NodeSearchResult) => { label: string; detail: string };

export interface PathFinderPanelProps {
  /** Inject the autocomplete searcher. Returns the top-N nodes for a query. */
  searchNodes: (query: string, limit: number) => Promise<NodeSearchResult[]>;
  /** Inject the path finder. Returns the engine's `GraphPath` payload. */
  findPath: (from: string, to: string) => Promise<GraphPath>;
  /** Called with the resolved path's node ids when a path is found. */
  onPathFound: (pathNodes: string[]) => void;
  /** Clear any prior highlighted path in the parent graph canvas. */
  onClear: () => void;
  /** Close the panel. */
  onClose: () => void;
  /** Pre-fill values driven by the parent's context-menu. */
  initialFrom?: string;
  initialTo?: string;
  /** Override any of the panel's words. */
  copy?: Partial<PathFinderCopy>;
  /** Label suggestions yourself; by default a file path and its language. */
  describeOption?: PathFinderOptionDescriber;
}

type Labels = ReadonlyMap<string, string>;

/** Labels that tell same-named files among these nodes apart by their folders. */
function useFileLabels(ids: string[]): Labels {
  const key = ids.join("\n");
  return useMemo(() => disambiguateBasenames(key.split("\n").map((id) => filePathOf(id) ?? id)), [key]);
}

/** A node as a reader knows it: the file name (and symbol), its folder below. */
function NodeName({ id, labels }: { id: string; labels: Labels }) {
  const path = filePathOf(id);
  if (!path) return <span className="min-w-0 font-mono text-xs [overflow-wrap:anywhere]">{id}</span>;
  return <FilePath path={path} mode="stacked" symbol={symbolNameOf(id)} labels={labels} />;
}

interface NodeAutocompleteProps {
  searchNodes: PathFinderPanelProps["searchNodes"];
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
  topHeading: string;
  describeOption?: PathFinderOptionDescriber | undefined;
  labels: Labels;
  /** Where the suggestions show: one place in the panel for both fields, so they cover neither. */
  listSlot: HTMLElement | null;
  onSubmit?: () => void;
}

function NodeAutocomplete({
  searchNodes,
  value,
  onChange,
  placeholder,
  topHeading,
  describeOption,
  labels,
  listSlot,
  onSubmit,
}: NodeAutocompleteProps) {
  // null until a search has answered; the top files show meanwhile.
  const [results, setResults] = useState<NodeSearchResult[] | null>(null);
  const [topNodes, setTopNodes] = useState<NodeSearchResult[]>([]);
  // Set by the reader only (focus, typing), so results that arrive later never open the list.
  const [showDropdown, setShowDropdown] = useState(false);
  const debounced = useDebounce(value, 250);
  const topLoaded = useRef(false);
  // Hosts pass a new function on every render: only new text starts a search.
  const search = useRef(searchNodes);
  useEffect(() => {
    search.current = searchNodes;
  }, [searchNodes]);

  // Load top nodes by pagerank once for the dropdown
  useEffect(() => {
    if (topLoaded.current) return;
    topLoaded.current = true;
    search
      .current("", 20)
      .then(setTopNodes)
      .catch(() => {});
  }, []);

  // Search as user types
  useEffect(() => {
    if (debounced.trim().length < 2) {
      setResults(null);
      return;
    }
    // An answer for older text must not replace a newer one.
    let stale = false;
    const show = (found: NodeSearchResult[]) => {
      if (!stale) setResults(found);
    };
    search
      .current(debounced, 12)
      .then(show)
      .catch(() => show([]));
    return () => {
      stale = true;
    };
  }, [debounced]);

  const displayResults = results ?? topNodes;
  const optionLabels = useFileLabels(displayResults.map((r) => r.node_id));
  const listOpen = showDropdown && displayResults.length > 0;
  // Out of the field, the chosen file reads by its name; in it, the whole path is text to edit.
  const chosen = !describeOption && filePathOf(value) !== null && value.trim() !== "";

  const handleSelect = useCallback(
    (nodeId: string) => {
      onChange(nodeId);
      setShowDropdown(false);
    },
    [onChange],
  );

  return (
    <div className="grid [&>*]:[grid-area:1/1]">
      <input
        type="text"
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          setShowDropdown(true);
        }}
        onFocus={() => setShowDropdown(true)}
        // At once, or the lists of both fields share the slot for a moment. Choosing is on mouse down, before the blur.
        onBlur={() => setShowDropdown(false)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            setShowDropdown(false);
            onSubmit?.();
          } else if (e.key === "Escape" && listOpen) {
            // Only the list closes.
            e.stopPropagation();
            setShowDropdown(false);
          }
        }}
        placeholder={placeholder}
        aria-label={placeholder}
        title={value || undefined}
        spellCheck={false}
        className={cn(
          FIELD_CLASS,
          "peer min-h-11 w-full min-w-0 px-3 font-mono text-xs",
          chosen && "not-focus:text-transparent",
        )}
      />
      {chosen && (
        <span aria-hidden className="pointer-events-none flex min-w-0 items-center px-3 py-1.5 peer-focus:invisible">
          <NodeName id={value} labels={labels} />
        </span>
      )}
      {listOpen &&
        listSlot &&
        createPortal(
          <>
            {displayResults === topNodes && (
              <p className="pb-1 text-[11px] text-[var(--color-text-tertiary)]">{topHeading}</p>
            )}
            <ul className="divide-y divide-[var(--color-border-default)]">
              {displayResults.map((r) => {
                const described = describeOption?.(r);
                return (
                  <li key={r.node_id}>
                    <button
                      type="button"
                      className="flex w-full items-baseline justify-between gap-3 py-2 text-left text-xs text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-selected)]"
                      onMouseDown={() => handleSelect(r.node_id)}
                    >
                      {described ? (
                        <span className="min-w-0 [overflow-wrap:anywhere]">{described.label}</span>
                      ) : (
                        <NodeName id={r.node_id} labels={optionLabels} />
                      )}
                      <span
                        className={cn("shrink-0 text-[11px] text-[var(--color-text-tertiary)]", !described && "capitalize")}
                      >
                        {described ? described.detail : r.language}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </>,
          listSlot,
        )}
    </div>
  );
}

export function PathFinderPanel({
  searchNodes,
  findPath,
  onPathFound,
  onClear,
  onClose,
  initialFrom = "",
  initialTo = "",
  copy: copyOverrides,
  describeOption,
}: PathFinderPanelProps) {
  const copy = { ...DEFAULT_COPY, ...copyOverrides };
  const [from, setFrom] = useState(initialFrom);
  const [to, setTo] = useState(initialTo);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<GraphPath | null>(null);
  const [listSlot, setListSlot] = useState<HTMLElement | null>(null);
  const steps = result?.path ?? [];
  const stepLabels = useFileLabels(steps);
  const fieldLabels = useFileLabels([from, to]);
  const [error, setError] = useState<string | null>(null);

  // Sync initial values when they change from context menu
  useEffect(() => {
    if (initialFrom) setFrom(initialFrom);
  }, [initialFrom]);
  useEffect(() => {
    if (initialTo) setTo(initialTo);
  }, [initialTo]);

  const handleFind = useCallback(async () => {
    if (loading || !from.trim() || !to.trim()) return;
    setLoading(true);
    setError(null);
    setResult(null);
    onClear();
    try {
      const res = await findPath(from.trim(), to.trim());
      setResult(res);
      if (res.path && res.path.length > 0) {
        onPathFound(res.path);
      } else {
        setError(copy.noPath);
      }
    } catch {
      setError(copy.noPath);
    } finally {
      setLoading(false);
    }
  }, [loading, from, to, findPath, onPathFound, onClear, copy.noPath]);

  const handleClear = useCallback(() => {
    setFrom("");
    setTo("");
    setResult(null);
    setError(null);
    onClear();
  }, [onClear]);

  return (
    // Fills the graph's side rail, like the other panels there.
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-[var(--color-border-default)] px-4 py-3">
        <h2 className="text-sm font-medium text-[var(--color-text-primary)]">{copy.title}</h2>
        <button
          type="button"
          onClick={onClose}
          aria-label={copy.close}
          title={copy.close}
          className="shrink-0 rounded p-1 text-[var(--color-text-tertiary)] transition-colors hover:bg-[var(--color-bg-selected)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        <div className="space-y-2">
          <NodeAutocomplete
            searchNodes={searchNodes}
            value={from}
            onChange={setFrom}
            placeholder={copy.fromPlaceholder}
            topHeading={copy.topHeading}
            describeOption={describeOption}
            labels={fieldLabels}
            listSlot={listSlot}
            onSubmit={handleFind}
          />
          <NodeAutocomplete
            searchNodes={searchNodes}
            value={to}
            onChange={setTo}
            placeholder={copy.toPlaceholder}
            topHeading={copy.topHeading}
            describeOption={describeOption}
            labels={fieldLabels}
            listSlot={listSlot}
            onSubmit={handleFind}
          />
          <Button
            size="sm"
            onClick={handleFind}
            disabled={!from.trim() || !to.trim() || loading}
            className="h-9 w-full"
          >
            {loading && <Spinner size="sm" />}
            {copy.submit}
          </Button>
        </div>

        {/* The suggestions take the result's place while a field is in use. */}
        <div ref={setListSlot} className="peer mt-4 border-t border-[var(--color-border-default)] pt-3 empty:hidden" />
        {(steps.length > 0 || error) && (
          <div className="mt-4 border-t border-[var(--color-border-default)] pt-3 peer-[:not(:empty)]:hidden">
            <div className="flex items-baseline justify-between gap-3">
              <p role="status" className="text-xs text-[var(--color-text-secondary)]">
                {error ?? copy.hops(result?.distance ?? 0)}
              </p>
              <button
                type="button"
                onClick={handleClear}
                className="shrink-0 rounded text-xs text-[var(--color-text-secondary)] underline-offset-4 transition-colors hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
              >
                {copy.clear}
              </button>
            </div>
            {steps.length > 0 && (
              <ol className="mt-2 space-y-3">
                {steps.map((id, i) => (
                  <li key={i} className="grid grid-cols-[0.875rem_minmax(0,1fr)] gap-x-2 text-[var(--color-text-primary)]">
                    <span aria-hidden className="pt-0.5 text-[var(--color-text-tertiary)]">
                      {i > 0 && <ArrowDown className="h-3 w-3" />}
                    </span>
                    <div className="min-w-0">
                      <NodeName id={id} labels={stepLabels} />
                      {result?.guessed_hops?.includes(i - 1) && (
                        <p className="mt-0.5 text-[11px] text-[var(--color-text-tertiary)]" title={copy.nameMatchHint}>
                          {copy.nameMatch}
                        </p>
                      )}
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
