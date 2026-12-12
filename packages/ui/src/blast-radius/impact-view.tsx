"use client";

/**
 * Impact view: pick a change, see how far it reaches and what to do about it.
 *
 * With a host that lists changes (`listChanges` + `analyzeChange`), the view
 * opens the most relevant change on arrival (work in progress, else the
 * checked-out branch) and names it in one compact picker at the top. Picking
 * files by hand stays available as a secondary path, and is the only path for
 * a host that does not list changes. Every result reads the same way: the
 * verdict and its figures with the actions; what to check, in order, beside
 * the map of where the change reaches, and what could not be checked; then
 * the evidence folded: the files that depend on it, every changed file, the
 * details (the change's size among them).
 *
 * Presentation and orchestration only: the host injects fetching, analysis,
 * file links and the reviewer slot through an {@link ImpactAdapter}, so web
 * and hosted render the same view from one source.
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import useSWR from "swr";
import { ChevronRight, Flame, Plus } from "lucide-react";
import type {
  AffectedSignal,
  BlastRadiusResponse,
  ChangeBlastRadiusResponse,
  ChangeCandidate,
  ChangeCandidatesResponse,
  ChangeReview,
} from "@repowise-dev/types/blast-radius";

import { Button } from "../ui/button";
import { Skeleton } from "../ui/skeleton";
import { Spinner } from "../ui/spinner";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../ui/select";
import { FilePathPicker } from "../health/file-path-picker";
import { ReviewDetails } from "./review-details";
import { BlastRadiusSteps } from "./blast-radius-steps";
import { BlastRadiusVerdict } from "./blast-radius-verdict";
import { AffectedByModule, ChangedFilesList, type DependentsFocus } from "./affected-files";
import { appendPage, hasEdges, isPartial, readReach, type Reach } from "./blast-map-model";
import {
  blockFocusPaths,
  buildStepMap,
  defaultStepBlock,
  stepWords,
  type StepBand,
  type StepBlock,
  type StepMap,
} from "./blast-step-model";
import { ChangePicker, changeName, type ChangeBadge } from "./change-picker";
import { HealthCheckButton, HealthCheckPanel, type HealthCheckState } from "./health-check-panel";
import type { HealthLane } from "./change-review-model";
import { count } from "./review-status";
import type { ImpactAdapter } from "./impact-adapter";
import { changeIdFromLink, changeLinkParam } from "./change-links";
import { toFriendlyMessage } from "../lib/errors";
import { disambiguateBasenames, formatNumber } from "../lib/format";
import { FilePath } from "../shared/file-path";
import { EmptyState } from "../shared/empty-state";

type Selection = { kind: "change"; id: string } | { kind: "files"; files: string[] };

interface Analysis {
  /** What was analyzed, so the verdict never names a newer pick than its numbers. */
  selection: Selection;
  result: BlastRadiusResponse & { affected_signals?: AffectedSignal[] };
  changedFiles: string[];
  changedTotal?: number;
  /** The depth it was read at, so a later page is read at the same one. */
  depth: number;
  /** A merge or pull request as the server resolved it: the forge's words, pinned to its commits. */
  change?: ChangeCandidate;
  /** A change's score and tests; undefined for picked files, null when the server had none. */
  review?: ChangeReview | null;
  reviewUnavailable?: string | null;
  /** The score and tests are read by their own request and have not answered yet. */
  reviewPending?: boolean;
}

const DEPTHS: { value: number; label: string }[] = [
  { value: 1, label: "Direct importers only" },
  { value: 2, label: "Up to 2 steps" },
  { value: 3, label: "Up to 3 steps" },
  { value: 4, label: "Up to 4 steps" },
  { value: 5, label: "Up to 5 steps" },
];

export { changeIdFromLink, changeLinkParam } from "./change-links";

const UNSET = { title: null, author: null, committed_at: null, ahead: null, files_changed: null, is_current: false };

/** A merge or pull request read off its link, named by the link's prefix until the server answers in the forge's words. */
function requestFor(id: string, kind: "mr" | "pr", ref: string): ChangeCandidate | undefined {
  const request = /^(\d+)(?:@([0-9a-f]{40})\.\.\.([0-9a-f]{40}))?$/.exec(ref);
  if (!request) return undefined;
  const number = Number(request[1]);
  return {
    ...UNSET,
    id,
    kind: "change_request",
    label: `${kind === "mr" ? "Merge request" : "Pull request"} ${number}`,
    number,
    change_term: kind === "mr" ? "merge request" : "pull request",
    base_sha: request[2] ?? null,
    head_sha: request[3] ?? null,
    base: null,
  };
}

/**
 * The candidate an id names: the listed one, else one read off the id itself,
 * so a linked change no longer in the list (a merged branch, an older commit)
 * keeps its name and its diff command.
 */
export function changeFor(id: string, listed: ChangeCandidate[]): ChangeCandidate | undefined {
  const found = listed.find((c) => c.id === id);
  if (found) return found;
  if (id === "working-tree") return { ...UNSET, id, kind: "working_tree", label: "Uncommitted changes", head_sha: null, base: null };
  const [kind, ...rest] = id.split(":");
  const ref = rest.join(":");
  if (kind === "branch") {
    const trunk = listed.find((c) => c.kind === "branch")?.base ?? null;
    return { ...UNSET, id, kind: "branch", label: ref, head_sha: null, base: trunk };
  }
  if (kind === "commit") return { ...UNSET, id, kind: "commit", label: ref.slice(0, 8), head_sha: ref, base: null };
  if (kind === "mr" || kind === "pr") return requestFor(id, kind, ref);
  return undefined;
}


/** The hand-picked-files form: search, paste, hotspot chips. */
function FilesForm({
  adapter,
  initial,
  busy,
  onAnalyze,
}: {
  adapter: ImpactAdapter;
  initial: string[];
  busy: boolean;
  onAnalyze: (files: string[]) => void;
}) {
  const [selected, setSelected] = useState<string[]>(initial);
  const { data: hotspots } = useSWR(
    `blast-radius-suggestions:${adapter.cacheKey}`,
    () => adapter.listHotspots(8),
    { revalidateOnFocus: false },
  );
  const labels = useMemo(
    () => disambiguateBasenames((hotspots ?? []).map((h) => h.file_path)),
    [hotspots],
  );
  const add = (paths: string[]) =>
    setSelected((prev) => [...new Set([...prev, ...paths.map((p) => p.trim()).filter(Boolean)])]);

  return (
    <div className="space-y-3">
      <FilePathPicker
        selected={selected}
        onAdd={add}
        onRemove={(p) => setSelected((prev) => prev.filter((x) => x !== p))}
        onSearch={(q) => adapter.searchFiles(q)}
      />
      {hotspots && hotspots.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {hotspots.map((h) => (
            <button
              key={h.file_path}
              type="button"
              onClick={() => add([h.file_path])}
              className="inline-flex items-center gap-1 rounded-full border border-[var(--color-border-default)] px-2 py-0.5 font-mono text-[11px] text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)]"
              aria-label={`Add hotspot ${h.file_path}`}
            >
              <Flame className="h-3 w-3" aria-hidden />
              <FilePath path={h.file_path} mode="distinguishing" labels={labels} className="max-w-[180px]" />
              <Plus className="h-3 w-3 opacity-60" aria-hidden />
            </button>
          ))}
        </div>
      )}
      <Button size="sm" variant="outline" className="max-sm:h-10" disabled={busy || selected.length === 0} onClick={() => onAnalyze(selected)}>
        {busy ? "Analyzing..." : "Analyze these files"}
      </Button>
    </div>
  );
}

function DepthSelect({ value, onChange }: { value: number; onChange: (depth: number) => void }) {
  return (
    <div className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
      <span id="blast-depth-label">How far to look</span>
      <Select value={String(value)} onValueChange={(v) => onChange(Number(v))}>
        <SelectTrigger aria-labelledby="blast-depth-label" className="h-8 w-auto gap-2 px-2.5 text-xs max-sm:h-10">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {DEPTHS.map((d) => (
            <SelectItem key={d.value} value={String(d.value)} className="text-xs">
              {d.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** No source file imports the change: one sentence, with the tests that do counted apart. */
function NoReach({ depth, tests }: { depth: number; tests: number }) {
  const within = depth === 1 ? "directly" : `within ${depth} steps`;
  const rest =
    tests > 0
      ? `; only ${count(tests, "test file")} ${tests === 1 ? "does" : "do"}, listed under Run these tests.`
      : ".";
  return (
    <p className="text-xs text-[var(--color-text-secondary)]">
      No source file imports the changed files {within}
      {rest}
    </p>
  );
}

/**
 * Evidence under the verdict, folded by default: what it says already leads
 * under What to check, and the page stays short until the reader asks for
 * the rest. `action` shows only while it is open.
 */
function FoldedSection({
  title,
  hint,
  action,
  children,
  open: openProp,
  onOpenChange,
}: {
  title: string;
  hint: string;
  action?: ReactNode;
  children: ReactNode;
  /** Held by the caller when something else on the page opens it. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [openState, setOpenState] = useState(false);
  const open = openProp ?? openState;
  const setOpen = (next: (v: boolean) => boolean) => {
    const value = next(open);
    setOpenState(value);
    onOpenChange?.(value);
  };
  return (
    <section className="space-y-3 border-t border-[var(--color-border-default)] pt-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3>
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
            className="flex items-baseline gap-2 rounded-sm text-[15px] font-medium text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] max-sm:min-h-10 max-sm:items-center"
          >
            <ChevronRight
              className={`h-3.5 w-3.5 self-center text-[var(--color-text-tertiary)] transition-transform ${open ? "rotate-90" : ""}`}
              aria-hidden
            />
            {title}
            <span className="text-xs font-normal tabular-nums text-[var(--color-text-tertiary)]">{hint}</span>
          </button>
        </h3>
        {open && action}
      </div>
      {open && children}
    </section>
  );
}

/** The health check for one change: its state and how to run it. */
interface ChangeCheck {
  state: HealthCheckState | undefined;
  onRun: () => void;
}

/** What a picked block narrows the dependents list to, and how the list names it. */
function stepFocus(block: StepBlock, reach: Reach): DependentsFocus {
  const label =
    block.column === 0 ? `what ${block.label} reaches directly` : `${block.label}, ${stepWords(block.column)} away`;
  return { label, paths: blockFocusPaths(block, reach) };
}

/** A picked band narrows the list to the files it pulls in. */
function bandFocus(band: StepBand, map: { blocks: StepBlock[] }): DependentsFocus {
  const name = (key: string) => map.blocks.find((b) => b.key === key)?.label ?? key;
  return { label: `reached through ${name(band.from)} to ${name(band.to)}`, paths: new Set(band.paths) };
}

/** Steps whose "N more folders" the reader opened, and how to open or fold one. */
function useExpandedColumns() {
  const [expanded, setExpanded] = useState<ReadonlySet<number>>(() => new Set());
  const toggle = useCallback(
    (column: number) =>
      setExpanded((prev) => {
        const next = new Set(prev);
        if (next.has(column)) next.delete(column);
        else next.add(column);
        return next;
      }),
    [],
  );
  return { expanded, toggle };
}

/** The list row under the pointer, read back as the block it sits in. */
function useListHighlight(steps: StepMap) {
  const [hoverPath, setHoverPath] = useState<string | null>(null);
  const blockByPath = useMemo(() => {
    const byPath = new Map<string, string>();
    for (const b of steps.blocks) for (const p of b.paths) byPath.set(p, b.key);
    return byPath;
  }, [steps]);
  return { highlightKey: hoverPath ? (blockByPath.get(hoverPath) ?? null) : null, setHoverPath };
}

/**
 * What the drawing narrows the dependents list to: a picked block (by
 * default the step-1 folder with the most poor-health files) or a picked
 * band, never both. A rebuilt map that drops either shows every file.
 */
function useStepSelection(steps: StepMap, reach: Reach) {
  const [pickedKey, setPickedKey] = useState<string | null>(() => defaultStepBlock(steps)?.key ?? null);
  const [bandKey, setBandKey] = useState<string | null>(null);
  // A map read after the list (a server that pages) opens on its default block too.
  const drawn = steps.blocks.length > 0;
  const [wasDrawn, setWasDrawn] = useState(drawn);
  if (drawn !== wasDrawn) {
    setWasDrawn(drawn);
    if (drawn) setPickedKey(defaultStepBlock(steps)?.key ?? null);
  }
  const band = bandKey ? steps.bands.find((b) => b.key === bandKey) : undefined;
  // A band gone from the rebuilt map stays gone, rather than relighting if the map flips back.
  useEffect(() => {
    if (bandKey && !band) setBandKey(null);
  }, [bandKey, band]);
  const selected = pickedKey === null ? undefined : steps.blocks.find((b) => b.key === pickedKey);
  const selectedKey = band ? null : (selected?.key ?? null);
  const focus = useMemo(
    () => (band ? bandFocus(band, steps) : selected ? stepFocus(selected, reach) : undefined),
    [band, steps, selected, reach],
  );
  return {
    selectedKey,
    bandKey: band?.key ?? null,
    focus,
    // Picking the picked block again shows every file.
    pickBlock: (b: StepBlock) => {
      setBandKey(null);
      setPickedKey(selectedKey === b.key ? null : b.key);
    },
    pickBand: (b: StepBand) => setBandKey(bandKey === b.key ? null : b.key),
    clear: () => {
      setPickedKey(null);
      setBandKey(null);
    },
  };
}

function DependentsSection({
  reach,
  fileHref,
  focus,
  onClearFocus,
  onHoverPath,
  more,
}: {
  reach: Reach;
  fileHref: ((path: string) => string) | undefined;
  focus: DependentsFocus | undefined;
  onClearFocus: () => void;
  onHoverPath: (path: string | null) => void;
  more: ReachPages;
}) {
  const [filter, setFilter] = useState("");
  const loaded = reach.files.length + reach.tests.length;
  const total = reach.filesTotal + reach.testsTotal;
  return (
    <div className="space-y-3">
      <AffectedByModule
        reach={reach}
        fileHref={fileHref}
        query={filter}
        onQueryChange={setFilter}
        focus={focus}
        onClearFocus={onClearFocus}
        onHoverPath={onHoverPath}
      />
      {loaded < total && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
          <span>
            Listed by module from the nearest {formatNumber(loaded)} of {formatNumber(total)} files.
          </span>
          {more.onMore && (
            <button type="button" onClick={more.onMore} disabled={more.loading} className={QUIET_BUTTON}>
              {more.loading ? "Reading more..." : "Read more files"}
            </button>
          )}
          {more.error && <span role="alert">{more.error}</span>}
        </div>
      )}
      {reach.testsTotal > 0 && (
        <p className="text-xs text-[var(--color-text-tertiary)]">
          +{count(reach.testsTotal, "test file")} (under Run these tests)
        </p>
      )}
    </div>
  );
}

type ChangeResult = Analysis["result"] & Partial<ChangeBlastRadiusResponse>;
/** Reads one more slice of the picked change; absent for a hand-picked file set, which is never paged. */
type LoadPage = (input: { offset: number; limit?: number; withGraph?: boolean }) => Promise<ChangeResult>;

/** Reached files on the map: enough to draw a wide change's nearest steps in one request. */
const MAP_FILES = 5000;
/** A change reaching up to this many files draws its map on arrival; a wider one when asked. */
const AUTO_MAP_FILES = 2000;

interface ReachPages {
  onMore: (() => void) | undefined;
  loading: boolean;
  error: string | null;
}

/** A read the reader started: whether it is running, and its failure in words. */
function useRead(failure: string) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(
    async (read: () => Promise<void>) => {
      setLoading(true);
      setError(null);
      try {
        await read();
      } catch (err) {
        setError(toFriendlyMessage(err, failure));
      } finally {
        setLoading(false);
      }
    },
    [failure],
  );
  return { run, loading, error };
}

/** The analysis with every page read so far; a new analysis starts from its first page. */
function useReachPages(first: ChangeResult, loadPage: LoadPage | undefined): { result: ChangeResult; more: ReachPages } {
  const [read, setRead] = useState<{ first: ChangeResult; result: ChangeResult } | null>(null);
  const { run, loading, error } = useRead("Could not read more files.");
  const result = read?.first === first ? read.result : first;
  const next = result.next_offset;
  const onMore =
    loadPage && next != null
      ? () => void run(async () => setRead({ first, result: appendPage(result, await loadPage({ offset: next })) }))
      : undefined;
  return { result, more: { onMore, loading, error } };
}

/** Whether the list already carries the map's edges, and whether the map is read on arrival. */
function mapPlan(first: ChangeResult, loadPage: LoadPage | undefined): { inline: boolean; auto: boolean; total: number } {
  const total = first.transitive_total ?? first.transitive_affected.length;
  const inline = hasEdges(first) || !loadPage;
  return { inline, auto: !inline && total > 0 && total <= AUTO_MAP_FILES, total };
}

/**
 * The reach the map is drawn from. A server that pages leaves the edges out
 * until asked; the map reads them once, on arrival for a change of ordinary
 * reach and on request for a wide one. An older server sends them with the list.
 */
function useMapReach(first: ChangeResult, listReach: Reach, changedFiles: string[], loadPage: LoadPage | undefined) {
  const [drawn, setDrawn] = useState<{ first: ChangeResult; result: ChangeResult } | null>(null);
  const { run, loading, error } = useRead("Could not read the map.");
  const { inline, auto, total } = mapPlan(first, loadPage);
  const graph = drawn?.first === first ? drawn.result : null;
  const reach = useMemo(() => {
    if (inline) return listReach;
    return graph ? readReach(graph, changedFiles) : null;
  }, [inline, listReach, graph, changedFiles]);
  const open = () => {
    if (!inline && loadPage)
      void run(async () => setDrawn({ first, result: await loadPage({ offset: 0, limit: MAP_FILES, withGraph: true }) }));
  };
  const openRef = useRef(open);
  openRef.current = open;
  // Once per analysis: a failed read waits for the reader rather than retrying in a loop.
  const autoRead = useRef<ChangeResult | null>(null);
  useEffect(() => {
    if (!auto || autoRead.current === first) return;
    autoRead.current = first;
    openRef.current();
  }, [first, auto]);
  const partial = graph && isPartial(graph) ? { drawn: graph.transitive_affected.length, total } : null;
  return { reach, open, loading, error, partial };
}

/** How the picked change reads one more slice of itself; none for a hand-picked file set, which is never paged. */
function useLoadPage(adapter: ImpactAdapter, analysis: Analysis | null): LoadPage | undefined {
  // The analysis on screen, not the depth picker: a page read while a new depth loads joins the list it extends.
  // A merge request reads its pinned id, so a later page lists the same commits as the first.
  const changeId = analysis?.selection.kind === "change" ? (analysis.change?.id ?? analysis.selection.id) : null;
  const depth = analysis?.depth;
  return useMemo(() => {
    if (!changeId || depth == null || !adapter.analyzeChange) return undefined;
    return (input) => adapter.analyzeChange!({ changeId, maxDepth: depth, ...input });
  }, [changeId, depth, adapter]);
}

/**
 * How the reach spreads by import step: one bar per step, scaled to the
 * widest, the figure beside it. Counts only, so it draws for a change of any
 * size; the full map, folder by folder, stays a click away.
 */
export function ReachStepCounts({ byDepth }: { byDepth: number[] }) {
  if (byDepth.length === 0) return null;
  const most = Math.max(...byDepth, 1);
  return (
    <ul aria-label="Files that import the change, by import step" className="space-y-2">
      {byDepth.map((n, i) => (
        <li key={i} className="grid grid-cols-[4.5rem_minmax(0,1fr)_auto] items-center gap-3 text-xs">
          <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
            {stepWords(i + 1)}
          </span>
          <span className="h-2 overflow-hidden rounded-sm bg-[var(--color-bg-inset)]" aria-hidden>
            <span
              className="block h-full rounded-sm bg-[var(--color-text-secondary)]"
              style={{ width: `${Math.max(2, (n / most) * 100)}%` }}
            />
          </span>
          <span className="min-w-[3.5rem] text-right font-mono tabular-nums text-[var(--color-text-primary)]">
            {formatNumber(n)}
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Where the full map would be, for a change too wide to draw before the
 * reader asks: the per-step counts as the figure, then the button.
 */
function MapPrompt({
  files,
  byDepth,
  loading,
  error,
  onOpen,
}: {
  files: number;
  byDepth: number[];
  loading: boolean;
  error: string | null;
  onOpen: () => void;
}) {
  return (
    <div className="space-y-3">
      <p className="text-xs text-[var(--color-text-secondary)]">
        <span className="font-mono tabular-nums text-[var(--color-text-primary)]">{formatNumber(files)}</span> files import
        the changed files{byDepth.length > 0 ? ", by import step:" : "."}
      </p>
      <ReachStepCounts byDepth={byDepth} />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--color-text-secondary)]">
        {loading ? (
          <span className="flex items-center gap-2" role="status">
            <Spinner size="xs" />
            Reading the map...
          </span>
        ) : (
          <Button type="button" variant="outline" size="sm" onClick={onOpen}>
            Draw the full map
          </Button>
        )}
        {error && <span role="alert">{error}</span>}
      </div>
    </div>
  );
}

/** No map drawn: nothing selected, nothing highlighted. */
const NO_MAP: StepMap = { width: 0, height: 0, columns: [], blocks: [], bands: [], testsNotDrawn: 0, changedTestsNotDrawn: 0 };

function ReviewBody({
  analysis,
  change,
  check,
  markdownHref,
  health,
  fileHref,
  maxDepth,
  onDepth,
  loadPage,
  lead,
}: {
  analysis: Analysis;
  change: ChangeCandidate | undefined;
  check: ChangeCheck | undefined;
  markdownHref: string | undefined;
  health: HealthLane;
  fileHref: ((path: string) => string) | undefined;
  maxDepth: number;
  onDepth: (depth: number) => void;
  loadPage: LoadPage | undefined;
  lead: ReactNode;
}) {
  const { changedFiles, changedTotal, review, reviewUnavailable, reviewPending } = analysis;
  const pages = useReachPages(analysis.result, loadPage);
  const result = pages.result;
  const reach = useMemo(() => readReach(result, changedFiles), [result, changedFiles]);
  const drawing = useMapReach(analysis.result, reach, changedFiles, loadPage);
  const columns = useExpandedColumns();
  const steps = useMemo(
    () => (drawing.reach ? buildStepMap(drawing.reach, columns.expanded) : NO_MAP),
    [drawing.reach, columns.expanded],
  );
  const pick = useStepSelection(steps, drawing.reach ?? reach);
  const { highlightKey, setHoverPath } = useListHighlight(steps);
  // Picking a block or a band narrows the list, so the list opens to show it.
  const [listOpen, setListOpen] = useState(false);
  const reaches = reach.filesTotal > 0;
  const reachPanel = (
    <aside aria-label="Where it reaches" className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--color-border-default)] pb-2">
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
          Where it reaches
        </span>
        <DepthSelect value={maxDepth} onChange={onDepth} />
      </div>
      {!reaches ? (
        <NoReach depth={maxDepth} tests={reach.testsTotal} />
      ) : drawing.reach ? (
        <>
          <BlastRadiusSteps
            map={steps}
            selectedKey={pick.selectedKey}
            selectedBand={pick.bandKey}
            highlightKey={highlightKey}
            onSelect={(b) => {
              pick.pickBlock(b);
              setListOpen(true);
            }}
            onSelectBand={(b) => {
              pick.pickBand(b);
              setListOpen(true);
            }}
            onToggleColumn={columns.toggle}
            onClear={pick.clear}
          />
          {drawing.partial && (
            <p className="text-xs text-[var(--color-text-tertiary)]">
              Drawn from the nearest {formatNumber(drawing.partial.drawn)} of {formatNumber(drawing.partial.total)} files.
            </p>
          )}
        </>
      ) : (
        <MapPrompt
          files={reach.filesTotal}
          byDepth={reach.byDepth}
          loading={drawing.loading}
          error={drawing.error}
          onOpen={drawing.open}
        />
      )}
    </aside>
  );
  return (
    <>
      <BlastRadiusVerdict
        result={result}
        reach={reach}
        changedFiles={changedFiles}
        changedTotal={changedTotal}
        change={change}
        healthCheck={check?.state?.status === "done" ? check.state.result : undefined}
        extraActions={check && <HealthCheckButton state={check.state} onRun={check.onRun} />}
        markdownHref={markdownHref}
        review={review}
        reviewUnavailable={reviewUnavailable}
        reviewPending={reviewPending}
        health={health}
        fileHref={fileHref}
        reachPanel={reachPanel}
        lead={lead}
      />
      {check && <HealthCheckPanel state={check.state} fileHref={fileHref} />}
      {/* The list is the drawing's keyboard and screen-reader reading: a picked block narrows it and opens it. */}
      {reaches && (
        <FoldedSection
          title="Files that import the changed files"
          hint={formatNumber(reach.filesTotal)}
          open={listOpen}
          onOpenChange={setListOpen}
        >
          <DependentsSection
            reach={reach}
            fileHref={fileHref}
            focus={pick.focus}
            onClearFocus={pick.clear}
            onHoverPath={setHoverPath}
            more={pages.more}
          />
        </FoldedSection>
      )}
      <FoldedSection title="Changed files" hint={formatNumber(changedTotal ?? changedFiles.length)}>
        <ChangedFilesList result={result} reach={reach} fileHref={fileHref} />
      </FoldedSection>
      <ReviewDetails result={result} reach={reach} fileHref={fileHref} review={review} />
    </>
  );
}

function AnalyzingNote({ name, files }: { name: string; files: number | null }) {
  return (
    <p className="flex min-w-0 items-center gap-2 text-xs text-[var(--color-text-secondary)]">
      <Spinner size="xs" />
      <span className="min-w-0 truncate">
        Reading what depends on {name}
        {files != null ? ` (${count(files, "file")})` : ""}...
      </span>
    </p>
  );
}

/**
 * One short announcement per pick: the reading note, then "Review ready."; the
 * review itself is read on demand, not announced. Out of the flow unless it
 * shows the note, so it never adds a gap.
 */
function PickStatus({ reading, files, ready }: { reading: string; files: number | null; ready: boolean }) {
  return (
    <div role="status" className={reading ? undefined : "sr-only"}>
      {reading ? <AnalyzingNote name={reading} files={files} /> : ready ? "Review ready." : null}
    </div>
  );
}

const QUIET_BUTTON =
  "rounded-sm text-xs max-sm:min-h-10 text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

function selectionKeyOf(selection: Selection | null): string {
  if (!selection) return "";
  return selection.kind === "change" ? `change:${selection.id}` : `files:${selection.files.join("\n")}`;
}

type Kept = Map<string, { at: number; analysis: Analysis }>;

/** Keep *answer* under *key*, newest last, dropping the oldest past the limit. */
function keepAnswer(seen: Kept, key: string, answer: Analysis): void {
  seen.delete(key);
  seen.set(key, { at: Date.now(), analysis: answer });
  // Oldest first in a Map, so the first key is the one to drop.
  if (seen.size > KEPT_ANALYSES) seen.delete(seen.keys().next().value!);
}

/**
 * *next* with its review filled in, and whether to keep it; null for a pick
 * already replaced, which asks for nothing more (its review would only slow
 * the next one). The review does not depend on the depth, so one read at
 * another depth is reused; one that could not be fetched is not kept, so going
 * back to the change asks again.
 */
async function withReview(
  adapter: ImpactAdapter,
  sel: Selection,
  next: Analysis,
  seen: Kept,
  current: () => boolean,
): Promise<{ analysis: Analysis; keep: boolean } | null> {
  const changeId = (next.result as { change_id?: string }).change_id;
  const known = reviewAtAnotherDepth(seen, selectionKeyOf(sel), changeId);
  if (known) return { analysis: { ...next, ...known, reviewPending: false }, keep: true };
  if (!current()) return null;
  const asked = sel.kind === "change" ? sel.id : "";
  const reviewed = await readReview(adapter, changeId ?? asked);
  return {
    analysis: { ...next, ...reviewed.answer, reviewPending: false },
    keep: !reviewed.failed && keepsReview(reviewed.answer),
  };
}

type ReviewPart = Pick<Analysis, "review" | "reviewUnavailable">;

/** A change's score and tests from their own request; a failed read shows as a review the server could not build. */
async function readReview(
  adapter: ImpactAdapter,
  changeId: string,
): Promise<{ answer: ReviewPart; failed: boolean }> {
  try {
    const r = await adapter.reviewChange!(changeId);
    return { answer: { review: r.review ?? null, reviewUnavailable: r.review_unavailable ?? null }, failed: false };
  } catch (err) {
    return {
      answer: { review: null, reviewUnavailable: toFriendlyMessage(err, "The review could not be read.") },
      failed: true,
    };
  }
}

/** The review a kept answer for the same pick at another depth already holds, if any. */
/**
 * Whether a review answer is worth keeping, as the server keeps one: not when
 * it has none, nor when its tests waited on another change's selection.
 */
function keepsReview(part: ReviewPart): boolean {
  return part.review != null && part.review.tests.status !== "busy";
}

function reviewAtAnotherDepth(
  seen: Kept,
  selectionKey: string,
  changeId: string | undefined,
): ReviewPart | undefined {
  for (const [key, { at, analysis }] of seen) {
    if (!key.startsWith(`${selectionKey}@`) || analysis.reviewPending || !keepsReview(analysis)) continue;
    // A merge request asked for by number may have moved: reuse only a review of the same commits.
    if ((analysis.result as { change_id?: string }).change_id !== changeId) continue;
    if (!keptIsFresh(analysis.selection, at)) continue;
    return { review: analysis.review ?? null, reviewUnavailable: analysis.reviewUnavailable ?? null };
  }
  return undefined;
}

async function analyzeSelection(
  adapter: ImpactAdapter,
  sel: Selection,
  depth: number,
  separateReview = false,
): Promise<Analysis> {
  if (sel.kind === "change") {
    const r = await adapter.analyzeChange!({
      changeId: sel.id,
      maxDepth: depth,
      ...(separateReview ? { review: false } : {}),
    });
    return {
      selection: sel,
      result: r,
      changedFiles: r.changed_files,
      changedTotal: r.changed_files_total,
      ...(r.change ? { change: r.change } : {}),
      ...(separateReview
        ? { review: null, reviewUnavailable: null, reviewPending: true }
        : { review: r.review ?? null, reviewUnavailable: r.review_unavailable ?? null }),
      depth,
    };
  }
  const r = await adapter.analyze({ changedFiles: sel.files, maxDepth: depth });
  return { selection: sel, result: r, changedFiles: sel.files, depth };
}

/** Answers kept per page, and how long one for a moving change (work in progress, a branch, a merge request) stays good. */
const KEPT_ANALYSES = 20;
const MOVING_MS = 60_000;

/** A commit, a pinned merge request or a hand-picked file set never changes under the reader; anything else can. */
function keptIsFresh(sel: Selection, at: number): boolean {
  if (sel.kind === "files" || sel.id.startsWith("commit:") || /^(mr|pr):\d+@/.test(sel.id)) return true;
  return Date.now() - at < MOVING_MS;
}

/** The analysis of the current pick at the current depth; a slower answer for an earlier pick never lands. */
function useAnalysis(adapter: ImpactAdapter, selection: Selection | null, maxDepth: number) {
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [error, setError] = useState<AnalysisError | null>(null);
  // Answers already read on this page, so going back to a change is instant.
  const seen = useRef(new Map<string, { at: number; analysis: Analysis }>());
  const [loading, setLoading] = useState(false);
  const request = useRef(0);
  // Read through a ref: a host that rebuilds its adapter each render must not
  // re-run the analysis each render.
  const adapterRef = useRef(adapter);
  adapterRef.current = adapter;

  const run = useCallback(async (sel: Selection, depth: number, fresh = false) => {
    const ticket = ++request.current;
    const current = () => ticket === request.current;
    const cacheKey = `${selectionKeyOf(sel)}@${depth}`;
    const kept = fresh ? undefined : seen.current.get(cacheKey);
    setError(null);
    if (kept && keptIsFresh(sel, kept.at)) {
      setLoading(false);
      setAnalysis(kept.analysis);
      return;
    }
    setLoading(true);
    const adapter = adapterRef.current;
    // With its own request the review no longer holds the blast radius back.
    // It is asked for once the blast radius lands: run beside it, its test
    // selection's CPU work slowed the blast radius several times over. It reads
    // the id the analysis returns, so a merge or pull request is reviewed at
    // the commits it was pinned to. Ceiling: a branch or uncommitted work that
    // moves between the two requests is reviewed as it stands then; sending the
    // commits the analysis read with the review request is the upgrade.
    const separate = sel.kind === "change" && Boolean(adapter.reviewChange);
    let next: Analysis;
    try {
      next = await analyzeSelection(adapter, sel, depth, separate);
    } catch (err) {
      if (current()) {
        setAnalysis(null);
        setError(analysisError(err));
        setLoading(false);
      }
      return;
    }
    if (current()) {
      setAnalysis(next);
      setLoading(false);
    }
    if (!separate) {
      keepAnswer(seen.current, cacheKey, next);
      return;
    }
    const filled = await withReview(adapter, sel, next, seen.current, current);
    if (!filled) return;
    if (filled.keep) keepAnswer(seen.current, cacheKey, filled.analysis);
    if (current()) setAnalysis(filled.analysis);
  }, []);

  const key = selectionKeyOf(selection);
  useEffect(() => {
    if (selection) void run(selection, maxDepth);
    // Keyed by what was picked and the depth; `selection` itself is rebuilt per pick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, maxDepth, run]);
  const retry = useCallback(() => {
    if (selection) void run(selection, maxDepth, true);
  }, [selection, maxDepth, run]);
  return { analysis, error, loading, retry };
}

interface AnalysisError {
  message: string;
  /** The change is gone (merged, deleted, never indexed): retrying will not bring it back. */
  missing: boolean;
}

/** A failure in words a reader can act on; a missing change says so instead of printing the API's 404. */
function analysisError(err: unknown): AnalysisError {
  const status = (err as { status?: unknown } | null)?.status;
  const raw = toFriendlyMessage(err, "");
  const missing = status === 404 || /\b404\b|unknown (branch|commit|change)/i.test(raw);
  if (missing)
    return {
      missing,
      message:
        "That change is not in this repository any more: it may be merged, deleted or not indexed yet. Pick another above.",
    };
  return { missing, message: raw.replace(/^API error \d+:\s*/i, "") || "The analysis could not run." };
}

function AnalysisFailed({ error, onRetry }: { error: AnalysisError; onRetry: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs" role="alert">
      <span className="text-[var(--color-text-secondary)]">
        <span className="mr-1.5 inline-block h-2 w-2 rounded-full bg-[var(--color-error)]" aria-hidden />
        {error.message}
      </span>
      {!error.missing && (
        <button type="button" onClick={onRetry} className={QUIET_BUTTON}>
          Try again
        </button>
      )}
    </div>
  );
}

/** The page's shape while the first answer is read, so nothing jumps when it lands. */
function ReviewSkeleton() {
  return (
    <div className="space-y-6" aria-hidden>
      <div className="space-y-3">
        <Skeleton className="h-5 w-72 max-w-full" />
        <Skeleton className="h-3.5 w-96 max-w-full" />
        <div className="flex flex-wrap gap-6">
          <Skeleton className="h-4 w-28" />
          <Skeleton className="h-4 w-56" />
          <Skeleton className="h-4 w-24" />
        </div>
        <div className="flex gap-2">
          <Skeleton className="h-7 w-40 max-sm:h-10" />
          <Skeleton className="h-7 w-36 max-sm:h-10" />
        </div>
      </div>
      <div className="grid gap-x-10 gap-y-6 border-t border-[var(--color-border-default)] pt-5 xl:grid-cols-2">
        {[0, 1].map((col) => (
          <div key={col} className="space-y-2.5">
            <Skeleton className="h-4 w-32" />
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-3.5 w-full" />
            ))}
          </div>
        ))}
      </div>
      {/* The evidence below arrives folded: one header row each. */}
      {[0, 1].map((row) => (
        <div key={row} className="border-t border-[var(--color-border-default)] pt-5">
          <Skeleton className="h-4 w-40" />
        </div>
      ))}
    </div>
  );
}

/** Health checks by change id: run on demand, kept for the page's life. */
function useHealthChecks(adapter: ImpactAdapter) {
  const [checks, setChecks] = useState<Record<string, HealthCheckState>>({});
  const adapterRef = useRef(adapter);
  adapterRef.current = adapter;
  const run = useCallback(async (changeId: string) => {
    const check = adapterRef.current.checkHealth;
    if (!check) return;
    setChecks((prev) => ({ ...prev, [changeId]: { status: "running" } }));
    try {
      const result = await check(changeId);
      setChecks((prev) => ({ ...prev, [changeId]: { status: "done", result } }));
    } catch (err) {
      setChecks((prev) => ({
        ...prev,
        [changeId]: { status: "error", message: toFriendlyMessage(err, "The health check could not run.") },
      }));
    }
  }, []);
  return { checks, run };
}

function ReviewHeader({
  listsChanges,
  changes,
  changesLoading,
  picked,
  filesName,
  filesOpen,
  onToggleFiles,
  onPick,
  badge,
  pickerFooter,
}: {
  listsChanges: boolean;
  changes: ChangeCandidatesResponse | undefined;
  changesLoading: boolean;
  picked: ChangeCandidate | undefined;
  filesName: string;
  filesOpen: boolean;
  onToggleFiles: () => void;
  onPick: (id: string) => void;
  badge: ChangeBadge | undefined;
  pickerFooter: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      <span className="text-[15px] text-[var(--color-text-secondary)]">Reviewing</span>
      {(filesName || !listsChanges) && (
        <span className="text-[15px] font-medium text-[var(--color-text-primary)]">{filesName || "the files you pick"}</span>
      )}
      {listsChanges && (
        <ChangePicker
          data={changes}
          loading={changesLoading}
          selected={picked}
          onSelect={onPick}
          badge={badge}
          footer={pickerFooter}
        />
      )}
      {listsChanges && (
        <button type="button" aria-expanded={filesOpen} onClick={onToggleFiles} className={QUIET_BUTTON}>
          {filesOpen ? "Hide the file picker" : "Pick files instead"}
        </button>
      )}
    </div>
  );
}

function ResultPane({
  state,
  pickedName,
  pickedFiles,
  empty,
  shownChange,
  check,
  markdownHref,
  health,
  fileHref,
  maxDepth,
  onDepth,
  loadPage,
  lead,
}: {
  state: ReturnType<typeof useAnalysis>;
  pickedName: string;
  /** The picked change's file count from the listing, shown while its analysis is read. */
  pickedFiles: number | null;
  empty: ReactNode;
  shownChange: ChangeCandidate | undefined;
  check: ChangeCheck | undefined;
  markdownHref: string | undefined;
  health: HealthLane;
  fileHref: ((path: string) => string) | undefined;
  maxDepth: number;
  onDepth: (depth: number) => void;
  loadPage: LoadPage | undefined;
  lead: ReactNode;
}) {
  const { analysis, error, loading, retry } = state;
  return (
    <section className="min-w-0 space-y-6">
      <PickStatus reading={loading ? pickedName : ""} files={pickedFiles} ready={Boolean(analysis && !error)} />
      {empty}
      {error && <AnalysisFailed error={error} onRetry={retry} />}
      {loading && !analysis && <ReviewSkeleton />}
      {analysis && (
        <div className={loading ? "space-y-6 opacity-60 transition-opacity" : "space-y-6"}>
          <ReviewBody
            // A new pick starts with no module filter left over from the last one.
            key={selectionKeyOf(analysis.selection)}
            analysis={analysis}
            change={shownChange}
            check={check}
            markdownHref={markdownHref}
            health={health}
            fileHref={fileHref}
            maxDepth={maxDepth}
            onDepth={onDepth}
            loadPage={loadPage}
            lead={lead}
          />
        </div>
      )}
    </section>
  );
}

/** The shown change's review as Markdown, with the health check once the reader has run it here. */
function markdownHrefFor(
  adapter: ImpactAdapter,
  change: ChangeCandidate | undefined,
  maxDepth: number,
  check: ChangeCheck | undefined,
): string | undefined {
  if (!change || !adapter.changeMarkdownHref) return undefined;
  return adapter.changeMarkdownHref({ changeId: change.id, maxDepth, healthCheck: check?.state?.status === "done" });
}

/**
 * Whether the host can read both sides of a change (an older server reports a
 * checkout instead); `undefined` until the change list answers, which a
 * change opened from a link does not wait for.
 */
function checkSupported(changes: ChangeCandidatesResponse | undefined): boolean | undefined {
  if (!changes) return undefined;
  return changes.health_check_supported ?? changes.working_tree_supported;
}

/** Where the health check stands for the change on screen; a host without one says nothing. */
function healthLane(
  change: ChangeCandidate | undefined,
  hostChecks: boolean,
  canCheck: boolean | undefined,
  listFailed: boolean,
  state: HealthCheckState | undefined,
): HealthLane {
  if (!change || !hostChecks) return "not_a_change";
  // Only a server that answered "no checkout" is one; a list still loading is not.
  if (canCheck === false) return "unsupported";
  if (canCheck === undefined && listFailed) return "unknown";
  return state?.status ?? "not_run";
}

const EMPTY_WITH_LIST =
  "There is no uncommitted work, no branch ahead of the default branch, and no indexed commit yet. Pick files to see what depends on them.";
const EMPTY_WITHOUT_LIST =
  "Search or paste the files a change touches to see what depends on them, what usually changes with them, and who should review.";

/**
 * A merge request opened by number comes back pinned to its commits: the
 * link takes the pinned id, once, so sharing it shows the same diff later.
 */
function usePinnedLink(analysis: Analysis | null, onChangePicked: ((linkParam: string) => void) | undefined) {
  const onPicked = useRef(onChangePicked);
  onPicked.current = onChangePicked;
  const pinned = useRef<string | null>(null);
  const asked = analysis?.selection.kind === "change" ? analysis.selection.id : null;
  const resolvedId = analysis?.change?.id ?? null;
  useEffect(() => {
    // Another pick clears it, so opening the same request again pins the link again.
    if (!resolvedId) pinned.current = null;
    if (!resolvedId || resolvedId === asked || pinned.current === resolvedId) return;
    pinned.current = resolvedId;
    onPicked.current?.(changeLinkParam(resolvedId));
  }, [asked, resolvedId]);
}

export function ImpactView({
  adapter,
  initialFiles,
  initialChange,
  onChangePicked,
  leadVerdict,
  changeBadge,
  pickerFooter,
  emptyState,
}: {
  adapter: ImpactAdapter;
  /**
   * Files to analyze on arrival: the file card's "Blast Radius" button and
   * the symbol drawer's CTA both link here with the path already chosen.
   */
  initialFiles?: string[];
  /** A shared link's change (`wip`, a branch, a full sha, `mr:<n>`); files win when both are given. */
  initialChange?: string | undefined;
  /** Called with the link value when the reader picks a change, so the host can put it in the URL. */
  onChangePicked?: ((linkParam: string) => void) | undefined;
  /**
   * A verdict the host already holds for the change on screen (a review it ran
   * elsewhere), or null for none. Given, it leads in place of the view's own
   * status line; the view's figures stay under it, labelled as live reach.
   * Asked of the change the numbers belong to, never of a newer pick.
   */
  leadVerdict?: ((change: ChangeCandidate) => ReactNode) | undefined;
  /** A mark beside each change in the picker (the host's verdict for it, say); null for none. Text only: it sits inside the row's button. */
  changeBadge?: ChangeBadge | undefined;
  /** A line under the picker's list, such as a link to every change the host knows of. */
  pickerFooter?: ReactNode;
  /** Shown instead of the view's own "Pick a change" message when nothing is picked; the host knows why. */
  emptyState?: ReactNode;
}) {
  const listsChanges = Boolean(adapter.listChanges && adapter.analyzeChange);
  const { data: changes, error: changesError, isLoading: changesLoading } = useSWR(
    listsChanges ? `blast-radius-changes:${adapter.cacheKey}` : null,
    // A shared link opens its own change at once: warming the default would hold its tests back.
    () => adapter.listChanges!(initialChange ? { warm: false } : undefined),
    { revalidateOnFocus: false },
  );

  const seed = (initialFiles ?? []).filter(Boolean);
  const seedKey = seed.join("\n");
  const [selection, setSelection] = useState<Selection | null>(() => {
    if (seed.length > 0) return { kind: "files", files: seed };
    if (initialChange && listsChanges) return { kind: "change", id: changeIdFromLink(initialChange) };
    return null;
  });
  const [filesOpen, setFilesOpen] = useState(!listsChanges || seed.length > 0);
  const [maxDepth, setMaxDepth] = useState(3);
  const state = useAnalysis(adapter, selection, maxDepth);
  const health = useHealthChecks(adapter);

  // A new file seed (following another file's CTA) replaces the selection.
  useEffect(() => {
    if (seedKey) setSelection({ kind: "files", files: seedKey.split("\n") });
  }, [seedKey]);

  // Open the most relevant change once the list arrives, unless a file seed
  // or an earlier click already chose something.
  useEffect(() => {
    if (!selection && changes?.default_id) setSelection({ kind: "change", id: changes.default_id });
  }, [changes, selection]);

  const listed = changes?.changes ?? [];
  // The change the numbers on screen belong to, so they never wear a newer pick's name.
  const analyzed = state.analysis?.selection;
  const resolved = state.analysis?.change;
  const picked =
    selection?.kind === "change"
      ? (analyzed?.kind === "change" && analyzed.id === selection.id && resolved) || changeFor(selection.id, listed)
      : undefined;
  const shownChange = analyzed?.kind === "change" ? (resolved ?? changeFor(analyzed.id, listed)) : undefined;
  usePinnedLink(state.analysis, onChangePicked);
  const filesName = selection?.kind === "files" ? count(selection.files.length, "picked file") : "";
  const canCheck = checkSupported(changes);
  const check: ChangeCheck | undefined =
    shownChange && adapter.checkHealth && canCheck
      ? { state: health.checks[shownChange.id], onRun: () => void health.run(shownChange.id) }
      : undefined;
  const healthState = healthLane(shownChange, Boolean(adapter.checkHealth), canCheck, Boolean(changesError), check?.state);
  const fileHref = adapter.fileHref ? (p: string) => adapter.fileHref!(p) : undefined;
  const loadPage = useLoadPage(adapter, state.analysis);
  const markdownHref = markdownHrefFor(adapter, shownChange, maxDepth, check);
  const pickChange = (id: string) => {
    setSelection({ kind: "change", id });
    setFilesOpen(false);
    onChangePicked?.(changeLinkParam(id));
  };
  const empty =
    !selection &&
    !changesLoading &&
    (emptyState != null && emptyState !== false ? (
      emptyState
    ) : (
      <EmptyState title="Pick a change" description={listsChanges ? EMPTY_WITH_LIST : EMPTY_WITHOUT_LIST} />
    ));
  const lead = shownChange && leadVerdict ? leadVerdict(shownChange) : null;

  return (
    // Bottom room so the floating chat launcher never covers the last row.
    <div className="min-w-0 space-y-6 pb-24" aria-busy={state.loading}>
      <ReviewHeader
        listsChanges={listsChanges}
        changes={changes}
        changesLoading={changesLoading}
        picked={picked}
        filesName={filesName}
        filesOpen={filesOpen}
        onToggleFiles={() => setFilesOpen((v) => !v)}
        onPick={pickChange}
        badge={changeBadge}
        pickerFooter={pickerFooter}
      />
      {changesError && (
        <p className="text-xs text-[var(--color-error)]">{toFriendlyMessage(changesError, "Could not list changes.")}</p>
      )}
      {filesOpen && (
        <FilesForm
          key={seedKey}
          adapter={adapter}
          initial={selection?.kind === "files" ? selection.files : seed}
          busy={state.loading}
          onAnalyze={(files) => setSelection({ kind: "files", files })}
        />
      )}
      <ResultPane
        state={state}
        pickedName={picked ? changeName(picked) : filesName}
        pickedFiles={picked ? picked.files_changed : selection?.kind === "files" ? selection.files.length : null}
        empty={empty}
        shownChange={shownChange}
        check={check}
        markdownHref={markdownHref}
        health={healthState}
        fileHref={fileHref}
        maxDepth={maxDepth}
        onDepth={setMaxDepth}
        loadPage={loadPage}
        lead={lead}
      />
    </div>
  );
}
