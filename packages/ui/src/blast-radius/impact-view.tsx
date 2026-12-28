"use client";

/**
 * Impact view: pick a change, see how far it reaches and what to do about it.
 *
 * With a host that lists changes (`listChanges` + `analyzeChange`), the view
 * opens the most relevant change on arrival (work in progress, else the
 * checked-out branch) and names it in one compact picker at the top. Picking
 * files by hand stays available as a secondary path, and is the only path for
 * a host that does not list changes. `review-body.tsx` says how a result reads.
 *
 * Presentation and orchestration only: the host injects fetching, analysis,
 * file links and the reviewer slot through an {@link ImpactAdapter}, so web
 * and hosted render the same view from one source.
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import useSWR from "swr";
import { Flame, Plus } from "lucide-react";
import type { ChangeCandidate, ChangeCandidatesResponse, ChangeReview } from "@repowise-dev/types/blast-radius";

import { Button } from "../ui/button";
import { Skeleton } from "../ui/skeleton";
import { Spinner } from "../ui/spinner";
import { FilePathPicker } from "../health/file-path-picker";
import { ChangePicker, changeName, filled, type ChangeBadge } from "./change-picker";
import type { HealthCheckState } from "./health-check-panel";
import type { HealthLane } from "./change-review-model";
import { ReviewBody, type ChangeCheck } from "./review-body";
import { count } from "./review-status";
import { REACH_PAGE, type LoadPage, type ReachResult } from "./use-reach";
import type { ImpactAdapter } from "./impact-adapter";
import { changeIdFromLink, changeLinkParam } from "./change-links";
import { toFriendlyMessage } from "../lib/errors";
import { disambiguateBasenames } from "../lib/format";
import { FilePath } from "../shared/file-path";
import { EmptyState } from "../shared/empty-state";

type Selection = { kind: "change"; id: string } | { kind: "files"; files: string[] };

interface Analysis {
  /** What was analyzed, so the verdict never names a newer pick than its numbers. */
  selection: Selection;
  result: ReachResult;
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

/** The first read of a change takes far longer than the next ones, so a wait this long says why. */
const SLOW_READ_MS = 8_000;

function AnalyzingNote({ name, files }: { name: string; files: number | null }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW_READ_MS);
    return () => clearTimeout(timer);
  }, []);
  return (
    <p className="flex min-w-0 items-center gap-2 text-xs text-[var(--color-text-secondary)]">
      <Spinner size="xs" />
      <span className="min-w-0 [overflow-wrap:anywhere]">
        Reading what depends on {name}
        {files != null ? ` (${count(files, "file")})` : ""}...
        {slow && " Reading a change for the first time can take a minute on a large repository."}
      </span>
    </p>
  );
}

/**
 * One short announcement per pick: the reading note, then "Review ready."; the
 * review itself is read on demand, not announced. Out of the flow unless it
 * shows the note, so it never adds a gap.
 */
function PickStatus({
  pickKey,
  reading,
  files,
  ready,
}: {
  /** What was picked: a new pick starts its own wait, a name that arrives late does not. */
  pickKey: string;
  reading: string;
  files: number | null;
  ready: boolean;
}) {
  return (
    <div role="status" className={reading ? undefined : "sr-only"}>
      {reading ? <AnalyzingNote key={pickKey} name={reading} files={files} /> : ready ? "Review ready." : null}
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
      // With the review apart, one request reads the whole reach with the map's edges.
      ...(separateReview ? { review: false, limit: REACH_PAGE, withGraph: true } : {}),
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
  const section = "border-t border-[var(--color-border-default)] py-7";
  return (
    <div aria-hidden>
      <div className={section}>
        <Skeleton className="h-7 w-48 max-w-full" />
        <Skeleton className="mt-2 h-4 w-96 max-w-full" />
        <div className="mt-6 flex flex-wrap gap-x-14 gap-y-4">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-16 w-28" />
          ))}
        </div>
      </div>
      <div className={section}>
        <Skeleton className="h-7 w-56 max-w-full" />
        <Skeleton className="mt-2 h-4 w-80 max-w-full" />
        <div className="mt-6 grid grid-cols-3 gap-x-16 gap-y-8 max-md:grid-cols-1">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-12 w-full" />
          ))}
        </div>
      </div>
      <div className={section}>
        <Skeleton className="h-7 w-24" />
        <Skeleton className="mt-2 h-4 w-96 max-w-full" />
      </div>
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
  pickedKey,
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
  pickedKey: string;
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
      <PickStatus pickKey={pickedKey} reading={loading ? pickedName : ""} files={pickedFiles} ready={Boolean(analysis && !error)} />
      {empty}
      {error && <AnalysisFailed error={error} onRetry={retry} />}
      {loading && !analysis && <ReviewSkeleton />}
      {analysis && (
        <div className={loading ? "opacity-60 transition-opacity" : undefined}>
          <ReviewBody
            // A new pick starts with no module or prompt left open from the last one.
            key={selectionKeyOf(analysis.selection)}
            result={analysis.result}
            changedFiles={analysis.changedFiles}
            changedTotal={analysis.changedTotal}
            review={analysis.review}
            reviewUnavailable={analysis.reviewUnavailable}
            reviewPending={analysis.reviewPending ?? false}
            change={shownChange}
            check={check}
            markdownHref={markdownHref}
            health={health}
            fileHref={fileHref}
            depth={analysis.depth}
            readingDepth={loading && maxDepth !== analysis.depth ? maxDepth : null}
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
  const markdownHref = markdownHrefFor(adapter, shownChange, state.analysis?.depth ?? maxDepth, check);
  const pickChange = (id: string) => {
    setSelection({ kind: "change", id });
    setFilesOpen(false);
    onChangePicked?.(changeLinkParam(id));
  };
  const empty =
    !selection &&
    !changesLoading &&
    (filled(emptyState) ? (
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
        pickedKey={selectionKeyOf(selection)}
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
