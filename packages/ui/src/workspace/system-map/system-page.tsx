"use client";

/**
 * The system page: the map in bands with the chosen part's answers beside it,
 * or, when there are too many parts for boxes, dots with names; systems with their
 * direct neighbours. The table of every part is always there.
 *
 * Presentation only. The host fetches the graph, keeps `state` in its URL and
 * passes loaders for the evidence and the impact of a part.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { GraphEvidence, RunView, SystemGraph } from "@repowise-dev/types/workspace";
import { claimCommandPaletteShortcut } from "../../lib/command-palette-scope";
import { changeFilter, fitsMap, isDrawable, startingFilter, type MapFilter } from "./connections";
import { traceWords } from "./link-words";
import { NOTE, TEXT_LINK } from "./map-styles";
import { SYSTEM_PAGE_COPY, type GapWhat, type SystemPageCopy } from "./page-copy";
import { WHOLE_SYSTEM, type SystemPageState } from "./page-state";
import { NO_GRAPH, buildView } from "./run-view";
import type { SearchHit, SystemMapRouteLoader } from "./search-index";
import { shortcutFor } from "./shortcuts";
import { SystemAnswers, type SystemPageHost } from "./system-answers";
import { SystemCanvas, type ShownTrace } from "./system-canvas";
import { boxOf } from "./system-drawing";
import { SystemMapSearch } from "./system-map-search";
import { SystemNeighbourhood } from "./system-neighbourhood";
import { PartsTable, SystemsTable } from "./system-tables";
import {
  RUN_ROLES,
  answersFor,
  countRepos,
  isOutside,
  isShared,
  nameList,
  namesOnly,
  neighbours,
  unlinkedParts,
  type NeighbourRow,
  type PartAnswers,
  type SystemGroup,
  type SystemPart,
  type SystemView,
} from "./system-view";
import { textMeasurer, type Measure } from "./text-fit";
import { traceFrom, wentOver, type TraceMode } from "./trace";
import { unreadByRepo, unreadWords } from "./unread";
import { useImpact, type Impact } from "./use-impact";
import { useSystemMapSearch } from "./use-system-map-search";

export interface SystemPageProps extends SystemPageHost {
  /** The stored services and links. A host with only a run view has none. */
  graph?: SystemGraph | undefined;
  /** What runs, when it was worked out; the page then shows that instead of the graph's services. */
  runView?: RunView | null | undefined;
  /** A run view whose outside systems are shown with the graph's services, when it does not replace them. */
  outsideFrom?: RunView | null | undefined;
  state: SystemPageState;
  /**
   * `navigates` is true when the change replaces what is on screen (a system
   * opened from the list under a map of dots), so the host can add a history entry for it.
   */
  onStateChange: (next: SystemPageState, navigates: boolean) => void;
  loadRoutes?: SystemMapRouteLoader | undefined;
  /** How much of the estate the graph rests on; said beside the gaps. */
  evidence?: GraphEvidence | null | undefined;
  copy?: SystemPageCopy | undefined;
}

/** Images the note names before "and N more": it is the only place that lists them. */
const UNPLACED_NAMES = 12;

/** The width before it can be measured, and where nothing has a size (tests). */
const ASSUMED_WIDTH = 1100;

/** From here the panel stands beside the map; below it, under it. */
const WIDE = 860;

function useWidth(ref: RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(ASSUMED_WIDTH);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setWidth(el.clientWidth || ASSUMED_WIDTH);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/** Measures text in the page's own fonts, again once they have loaded. */
function useMeasure(): Measure {
  const read = () => {
    if (typeof document === "undefined") return textMeasurer("sans-serif", "monospace");
    const style = getComputedStyle(document.documentElement);
    return textMeasurer(style.getPropertyValue("--font-sans") || "sans-serif", style.getPropertyValue("--font-mono") || "monospace");
  };
  const [measure, setMeasure] = useState<Measure>(read);
  useEffect(() => {
    let live = true;
    void document.fonts?.ready.then(() => live && setMeasure(read));
    return () => {
      live = false;
    };
  }, []);
  return measure;
}

/** `/` and Ctrl/Cmd+K search, Escape clears; the rules for when a key counts are `shortcutFor`'s. */
function useKeys(search: RefObject<HTMLInputElement | null>, clear: () => boolean): void {
  const live = useRef(clear);
  live.current = clear;
  useEffect(() => {
    // Ctrl/Cmd+K searches this page while it is on screen, so the app-wide palette stands down.
    const release = claimCommandPaletteShortcut("system-map");
    const onKeyDown = (e: KeyboardEvent) => {
      const action = shortcutFor(e);
      if (action === "search") search.current?.focus();
      else if (action !== "back" || !live.current()) return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      release();
    };
  }, [search]);
}

/** The part an id stands for: its own, its service's, a host's, or the first of a repository that is no part itself. */
const partNamed = (view: SystemView, id: string): SystemPart | undefined =>
  view.byId.get(id) ?? view.byService.get(id)?.[0] ?? view.parts.find((p) => p.run?.hosts.some((h) => h.id === id)) ?? view.parts.find((p) => p.repo === id && p.kind !== "unplaced");

/** The part and the system the state names, and whether it names one that is not here. */
function chosenIn(view: SystemView, state: SystemPageState) {
  const part = state.part ? partNamed(view, state.part) : undefined;
  const system = state.system ? view.systemById.get(state.system) : undefined;
  const missing = Boolean((state.part && !part) || (state.system && !system));
  return { part, system, missing };
}

/** Where the answers of a part are: beside the map, under it, or on their own. */
type AnswerPlace = "beside" | "under" | "alone";

/** Every way to move on the page. A choice made away from the map brings its answer into view and takes the focus there. */
function useMoves(root: RefObject<HTMLElement | null>, state: SystemPageState, onStateChange: SystemPageProps["onStateChange"], place: AnswerPlace, dots: boolean) {
  const { part, system, with: partner } = state;
  // A map of dots stays when a part is chosen; opening or leaving a system replaces it.
  const report = useCallback(
    (to: SystemPageState) => onStateChange(to, dots && to.system !== system),
    [onStateChange, dots, system],
  );
  const toAnswer = useCallback(
    (focus: boolean) => {
      const answer = root.current?.querySelector<HTMLElement>("h2[tabindex]");
      if (focus) answer?.focus({ preventScroll: true });
      if (place === "under" && part) answer?.scrollIntoView?.({ block: "center" });
      else if (place === "beside") root.current?.querySelector("[data-map]")?.scrollIntoView?.({ block: "nearest" });
      else root.current?.scrollIntoView?.({ block: "start" });
    },
    [root, part, place],
  );
  const waiting = useRef<{ focus: boolean } | null>(null);
  const go = useCallback(
    (next: Partial<SystemPageState>, onMap = false) => {
      const to = { ...WHOLE_SYSTEM, ...next };
      // Choosing what is already open changes nothing to wait for.
      if (to.part === part && to.system === system && to.with === partner) return onMap ? undefined : toAnswer(true);
      // A box keeps the focus; its answer beside it is already in view.
      waiting.current = onMap && place === "beside" ? null : { focus: !onMap };
      report(to);
    },
    [report, place, part, system, partner, toAnswer],
  );
  useEffect(() => {
    const wait = waiting.current;
    waiting.current = null;
    if (wait) toAnswer(wait.focus);
  }, [part, system, partner, toAnswer]);

  const show = useCallback((id: string) => go({ part: id }), [go]);
  const openSystem = useCallback(
    (s: SystemGroup) => go(s.parts.length === 1 ? { part: s.parts[0]! } : { system: s.id }),
    [go],
  );
  const open = useCallback((at: NeighbourRow["open"]) => go(at), [go]);
  const clear = useCallback(() => report(WHOLE_SYSTEM), [report]);
  // For a control that goes away with the answer it clears, so the focus is not lost with it.
  const leave = useCallback(() => {
    clear();
    ((part && root.current && boxOf(root.current, part)) || root.current)?.focus({ preventScroll: true });
  }, [root, clear, part]);
  const pick = useCallback(
    (hit: SearchHit) => {
      if (hit.kind === "group") go({ system: hit.id });
      else if (hit.kind === "service") go({ part: hit.id });
      else go({ part: hit.provider, with: hit.consumer });
    },
    [go],
  );
  return { go, show, openSystem, open, clear, leave, pick };
}

interface TraceState {
  part: string;
  mode: TraceMode;
  at: number;
}

/** The trace asked for on the open part. It ends when another part is opened. */
function useTrace(view: SystemView, part: SystemPart | undefined, answers: PartAnswers | null, impact: Impact, copy: SystemPageCopy) {
  const [state, setState] = useState<TraceState | null>(null);
  const live = state && state.part === part?.id ? state : null;
  if (state && !live) setState(null);
  const mode = live?.mode ?? null;
  const trace = useMemo(() => (mode && part ? traceFrom(view, part.id, mode, impact) : null), [view, part, mode, impact]);
  const tracing: ShownTrace | null =
    live && trace && answers
      ? { mode: live.mode, start: live.part, trace, at: Math.min(live.at, trace.steps.length - 1), said: traceWords(live.mode, trace, impact, answers, copy) }
      : null;
  return {
    tracing,
    /** Starts a trace on its first step, or ends it when it is the one shown. */
    toggle: (next: TraceMode) => part && setState(mode === next ? null : { part: part.id, mode: next, at: 1 }),
    step: (at: number) => live && setState({ ...live, at }),
    stop: () => setState(null),
  };
}

/** A trace is drawn over every kind of link it follows, whatever the reader had turned off, but for one with too many lines. */
function filterWith(filter: MapFilter, tracing: ShownTrace | null, view: SystemView, dots: boolean): MapFilter {
  if (!tracing) return filter;
  const steps = new Map(tracing.trace.steps.flatMap((ids, step) => ids.map((id) => [id, step] as const)));
  const over = view.others.filter((l) => wentOver([l], tracing.mode, steps)).map((l) => l.role);
  const drawn = [...new Set(over)].filter((role) => dots || fitsMap(view.others, role));
  return { hidden: new Set(), roles: new Set([...filter.roles, ...RUN_ROLES, ...drawn]) };
}

export function SystemPage({ graph = NO_GRAPH, runView, outsideFrom, state, onStateChange, loadRoutes, evidence, copy = SYSTEM_PAGE_COPY, ...host }: SystemPageProps) {
  const root = useRef<HTMLDivElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const width = useWidth(root);
  const measure = useMeasure();
  const view = useMemo(() => buildView(graph, runView, outsideFrom), [runView, graph, outsideFrom]);
  const dots = useMemo(() => !isDrawable(view), [view]);
  const { part, system, missing } = chosenIn(view, state);
  const chosen = part ?? system;
  const selected = part?.id ?? null;
  // An open system stands in for the map.
  const drawn = !system;
  const wide = width >= WIDE;
  const { go, show, openSystem, open, clear, leave, pick } = useMoves(root, { ...state, part: selected }, onStateChange, !drawn ? "alone" : wide ? "beside" : "under", dots);

  const answers = useMemo(() => (selected ? answersFor(view, selected) : null), [view, selected]);
  const impact = useImpact(host.loadImpact, part?.service ?? null);
  const { tracing, ...trace } = useTrace(view, part, answers, impact, copy);
  // The button that ends a trace goes away with it, and the part may move to another band.
  const done = useRef(false);
  useEffect(() => {
    if (done.current && !tracing && selected && root.current) boxOf(root.current, selected)?.focus({ preventScroll: true });
    done.current = false;
  }, [tracing, selected]);
  const [chosenFilter, setFilter] = useState<{ view: SystemView; filter: MapFilter } | null>(null);
  const filter = useMemo(() => (chosenFilter?.view === view ? chosenFilter.filter : startingFilter(view)), [chosenFilter, view]);
  const shown = useMemo(() => filterWith(filter, tracing, view, dots), [filter, tracing, view, dots]);

  useKeys(searchBox, () => {
    if (tracing) trace.stop();
    else if (state.part || state.system) clear();
    else return false;
    return true;
  });
  const diagnostics = host.diagnostics ?? graph.diagnostics;
  const unread = useMemo(() => unreadByRepo(diagnostics), [diagnostics]);
  const search = useSystemMapSearch(graph, view, pick, loadRoutes);
  const nameOf = useCallback((id: string) => view.byId.get(id)?.label ?? id, [view]);
  const searchField = <SystemMapSearch search={search} inputRef={searchBox} copy={copy} name={nameOf} />;
  const panel = part && answers && (
    <SystemAnswers
      key={part.id}
      {...host}
      part={part}
      view={view}
      graph={graph}
      answers={answers}
      impact={impact}
      unread={part.repo ? unreadWords(part.repo, unread, view.notes, copy) : []}
      tracing={tracing}
      onTrace={trace.toggle}
      openWith={state.with && (view.byId.has(state.with) ? state.with : (view.byService.get(state.with)?.[0]?.id ?? null))}
      onOpenWith={(partner) => onStateChange({ part: part.id, with: partner, system: null }, false)}
      onShow={show}
      onClear={leave}
      narrow={drawn && wide}
      copy={copy}
    />
  );

  return (
    <div ref={root} tabIndex={-1} className="flex flex-col gap-6 outline-none">
      {!drawn && searchField}
      {!drawn && chosen && <Trail part={part} view={view} onAll={leave} onSystem={openSystem} copy={copy} />}
      {missing && <p className={NOTE}>{copy.gone}</p>}

      {drawn ? (
        <SystemCanvas
          view={view}
          dots={dots}
          selected={selected}
          filter={shown}
          onFilter={(next) => {
            trace.stop();
            setFilter({ view, filter: changeFilter(filter, shown, next) });
          }}
          tracing={tracing}
          onStep={trace.step}
          onDone={() => {
            done.current = true;
            trace.stop();
          }}
          // Choosing the same part again clears it.
          onSelect={(id) => (id === selected ? clear() : go({ part: id }, true))}
          onClear={clear}
          width={width}
          wide={wide}
          measure={measure}
          panel={panel}
          search={searchField}
          copy={copy}
        />
      ) : (
        <>
          <Surroundings part={part} system={system} view={view} onOpen={open} copy={copy} />
          {panel}
        </>
      )}
      {drawn && dots && <SystemsList view={view} onOpen={openSystem} copy={copy} />}
      {drawn && <Gaps view={view} evidence={evidence} copy={copy} />}
      <Parts view={view} system={system} selected={selected} onShow={show} copy={copy} />
      <p role="status" className="sr-only">
        {chosen ? copy.announcePart(chosen.label) : copy.announceAll}
      </p>
    </div>
  );
}

/** Under a map of many parts: the systems they form, to open one. */
function SystemsList({ view, onOpen, copy }: { view: SystemView; onOpen: (s: SystemGroup) => void; copy: SystemPageCopy }) {
  const systems = view.systems.filter((s) => s.parts.length > 1);
  return systems.length > 0 ? <SystemsTable systems={systems} onOpen={onOpen} copy={copy} /> : null;
}

/** The table of every part, or of the open system's. */
function Parts({ view, system, ...rest }: { view: SystemView; system: SystemGroup | undefined; selected: string | null; onShow: (id: string) => void; copy: SystemPageCopy }) {
  const { copy } = rest;
  // An image that was not placed has nothing to say in a row; the note under the map names it.
  const parts = system ? system.parts.map((id) => view.byId.get(id)!) : view.parts.filter((p) => p.kind !== "unplaced").sort((a, b) => Number(isOutside(a)) - Number(isOutside(b)));
  const all = parts.some(isShared) ? copy.allWithOthers : copy.allParts;
  return <PartsTable key={system?.id ?? ""} title={system ? copy.partsIn(system.label) : all} parts={parts} view={view} {...rest} />;
}

/** What the reader of the running parts could not find, one sentence per reason. */
function noteWords(view: SystemView, copy: SystemPageCopy): string[] {
  const byCode = new Map<string, string[]>();
  const out: string[] = [];
  for (const { code, repo, text } of view.notes) {
    if (repo && copy.note(code, repo)) byCode.set(code, [...(byCode.get(code) ?? []), repo]);
    else out.push(`${text}.`);
  }
  return [...[...byCode].map(([code, repos]) => copy.note(code, nameList(repos, view, copy))!), ...out];
}

/** How far the stored evidence reaches, without what the sentences beside it already say. */
function evidenceWords(view: SystemView, evidence: GraphEvidence | null | undefined, said: ReadonlySet<string>, copy: SystemPageCopy): string | null {
  if (!evidence || evidence.state === "measured") return null;
  const reasons = evidence.reasons
    .filter((r) => !said.has(r.code))
    .map((r) => (r.code === "repos_without_contracts" && r.subjects.length ? copy.nothingRead(nameList(r.subjects, view, copy)) : r.message));
  return reasons.length ? `${evidence.state === "insufficient" ? copy.evidenceInsufficient : copy.evidencePartial}: ${reasons.join("; ")}.` : null;
}

/** What was not found: how many of each kind, and their names in words. */
function gapsIn(view: SystemView, evidence: GraphEvidence | null | undefined, copy: SystemPageCopy): { counts: string[]; lines: string[] } {
  const unplaced = view.parts.filter((p) => p.kind === "unplaced");
  const { packagesOnly, namesOrHistory, notFound } = unlinkedParts(view);
  const gaps = Object.entries({ notFound, packagesOnly, namesOrHistory, notPlaced: unplaced } satisfies Record<GapWhat, SystemPart[]>).filter(([, parts]) => parts.length) as [GapWhat, SystemPart[]][];
  const names = (what: GapWhat, parts: SystemPart[]) => nameList(parts.map((p) => p.id), view, copy, what === "notPlaced" ? UNPLACED_NAMES : undefined);
  const covered = new Set([...(notFound.length ? ["isolated_services"] : []), ...(packagesOnly.length ? ["services_without_runtime_edge"] : [])]);
  const lines = [
    ...gaps.map(([what, parts]) => copy[what](names(what, parts))),
    view.parts.some(isOutside) && copy.outsideNote,
    ...noteWords(view, copy),
    evidenceWords(view, evidence, covered, copy),
  ].filter((l): l is string => Boolean(l));
  return { counts: gaps.map(([what, parts]) => copy.gap(what, parts.length)), lines };
}

function Gaps({ view, evidence, copy }: { view: SystemView; evidence: GraphEvidence | null | undefined; copy: SystemPageCopy }) {
  const { counts, lines } = useMemo(() => gapsIn(view, evidence, copy), [view, evidence, copy]);
  if (namesOnly(view)) return <p className={NOTE}>{copy.namesOnly}</p>;
  return (
    <div className="-mt-2 flex flex-col gap-0.5 [overflow-wrap:anywhere]">
      <p className={NOTE}>
        <strong className="font-semibold text-[var(--color-text-primary)]">{copy.notEverything}</strong> {copy.missingLine}
      </p>
      {counts.length > 0 && <p className={NOTE}>{copy.gapCounts(counts)}</p>}
      {lines.length > 0 && (
        <details className={NOTE}>
          <summary className="w-fit cursor-pointer rounded-sm hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]">{copy.showMissing}</summary>
          {lines.map((line) => (
            <p key={line} className="m-0 mt-0.5 pl-4">
              {line}
            </p>
          ))}
        </details>
      )}
    </div>
  );
}

/** The way back from a system or part. One picked on the drawing is cleared beside its name instead. */
function Trail({ part, view, onAll, onSystem, copy }: { part: SystemPart | undefined; view: SystemView; onAll: () => void; onSystem: (s: SystemGroup) => void; copy: SystemPageCopy }) {
  const system = part ? view.systemById.get(part.system) : undefined;
  return (
    <nav aria-label={copy.backToAll} className="-mb-3 flex flex-wrap gap-x-1.5 text-xs">
      <button type="button" onClick={onAll} className={TEXT_LINK}>
        {copy.backToAll}
      </button>
      {system && system.parts.length > 1 && (
        <>
          <span aria-hidden className="text-[var(--color-text-secondary)]">
            /
          </span>
          <button type="button" onClick={() => onSystem(system)} className={TEXT_LINK}>
            {system.label}
          </button>
        </>
      )}
    </nav>
  );
}

interface HoodProps {
  view: SystemView;
  onOpen: (at: NeighbourRow["open"]) => void;
  copy: SystemPageCopy;
}

function Hood({ ids, view, ...rest }: HoodProps & { ids: readonly string[]; title: string; detail: string; heading: boolean }) {
  const sides = useMemo(() => {
    const inside = new Set(ids);
    return { usedBy: neighbours(view, inside, "usedBy"), uses: neighbours(view, inside, "uses") };
  }, [view, ids]);
  // Nothing on either side is said by the answers; an empty picture would add nothing.
  if (!sides.usedBy.parts && !sides.uses.parts && !rest.heading) return null;
  return <SystemNeighbourhood key={rest.title} {...sides} {...rest} />;
}

function SystemHood({ system, ...rest }: HoodProps & { system: SystemGroup }) {
  const repos = countRepos(system.parts.map((id) => rest.view.byId.get(id)!));
  return <Hood heading ids={system.parts} title={system.label} detail={rest.copy.systemSize(system.parts.length, repos)} {...rest} />;
}

function PartHood({ part, ...rest }: HoodProps & { part: SystemPart }) {
  const ids = useMemo(() => [part.id], [part.id]);
  return <Hood heading={false} ids={ids} title={part.name} detail={!part.repo || part.name === part.repo ? rest.copy.kind(part.kind) : rest.copy.inRepo(part.repo)} {...rest} />;
}

/** The direct neighbours of the open system, or of a part that is on no drawing. */
function Surroundings({ part, system, ...rest }: HoodProps & { part: SystemPart | undefined; system: SystemGroup | undefined }) {
  if (system) return <SystemHood system={system} {...rest} />;
  // The answers list the same neighbours, so a phone skips the picture of them.
  return part ? (
    <div className="hidden md:block">
      <PartHood part={part} {...rest} />
    </div>
  ) : null;
}
