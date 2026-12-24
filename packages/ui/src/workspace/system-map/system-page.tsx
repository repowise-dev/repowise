"use client";

/**
 * The system page: search first, then the drawing when it fits at a readable
 * size, otherwise systems with their direct neighbours. Selecting a part
 * answers four questions under it, with file and line, and the table of every
 * part is always there.
 *
 * Presentation only. The host fetches the graph, keeps `state` in its URL and
 * passes loaders for the evidence and the impact of a part.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { GraphEvidence, RunView, SystemGraph } from "@repowise-dev/types/workspace";
import { claimCommandPaletteShortcut } from "../../lib/command-palette-scope";
import { SYSTEM_PAGE_COPY, type SystemPageCopy } from "./page-copy";
import { WHOLE_SYSTEM, type SystemPageState } from "./page-state";
import type { SearchHit, SystemMapRouteLoader } from "./search-index";
import { shortcutFor } from "./shortcuts";
import { NOTE, SystemAnswers, TEXT_LINK, nameList, type SystemPageHost } from "./system-answers";
import { DrawingKey, SystemDrawing, drawSystem, type Drawing } from "./system-drawing";
import { SystemMapEvidenceNotice } from "./system-map-evidence-notice";
import { SystemMapSearch } from "./system-map-search";
import { SystemNeighbourhood } from "./system-neighbourhood";
import { PartsTable, SystemsTable } from "./system-tables";
import { buildRunSystemView } from "./run-view";
import { buildSystemView, countRepos, isShared, namesOnly, neighbours, unlinkedParts, type NeighbourRow, type SystemGroup, type SystemPart, type SystemView } from "./system-view";
import { useSystemMapSearch } from "./use-system-map-search";

export interface SystemPageProps extends SystemPageHost {
  /** The stored services and links. A host with only a run view has none. */
  graph?: SystemGraph | undefined;
  /** What runs, when it was worked out; the page then shows that instead of the graph's services. */
  runView?: RunView | null | undefined;
  state: SystemPageState;
  /**
   * `navigates` is true when the change replaces what is on screen (a system or
   * part opened from a list), so the host can add a history entry for it.
   */
  onStateChange: (next: SystemPageState, navigates: boolean) => void;
  loadRoutes?: SystemMapRouteLoader | undefined;
  /** How much of the estate the graph rests on; said beside the gaps. */
  evidence?: GraphEvidence | null | undefined;
  copy?: SystemPageCopy | undefined;
}

/** Images the note names before "and N more": it is the only place that lists them. */
const UNPLACED_NAMES = 12;

const NO_GRAPH = { nodes: [], edges: [] } as unknown as SystemGraph;

/** The width before it can be measured, and where nothing has a size (tests). */
const ASSUMED_WIDTH = 1100;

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

/** The part and the system the state names, and whether it names one that is not here. */
function chosenIn(view: SystemView, state: SystemPageState) {
  const part = state.part ? (view.byId.get(state.part) ?? view.byService.get(state.part)?.[0]) : undefined;
  const system = state.system ? view.systemById.get(state.system) : undefined;
  const missing = Boolean((state.part && !part) || (state.system && !system));
  return { part, system, missing };
}

/** Every way to move on the page. A choice made away from the drawing brings its answer into view and takes the focus there. */
function useMoves(root: RefObject<HTMLElement | null>, state: SystemPageState, onStateChange: SystemPageProps["onStateChange"], drawn: boolean) {
  const { part, system, with: partner } = state;
  const toAnswer = useCallback(() => {
    const answer = root.current?.querySelector<HTMLElement>("h2[tabindex]");
    answer?.focus({ preventScroll: true });
    // Under a drawing the answer starts far down the page.
    if (drawn && part) answer?.scrollIntoView?.({ block: "center" });
    else root.current?.scrollIntoView?.({ block: "start" });
  }, [root, part, drawn]);
  const waiting = useRef(false);
  const go = useCallback(
    (next: Partial<SystemPageState>, stay = false) => {
      const to = { ...WHOLE_SYSTEM, ...next };
      // Choosing what is already open changes nothing to wait for.
      if (to.part === part && to.system === system && to.with === partner) return stay ? undefined : toAnswer();
      waiting.current = !stay;
      onStateChange(to, !drawn);
    },
    [onStateChange, drawn, part, system, partner, toAnswer],
  );
  useEffect(() => {
    if (!waiting.current) return;
    waiting.current = false;
    toAnswer();
  }, [part, system, partner, toAnswer]);

  const show = useCallback((id: string) => go({ part: id }), [go]);
  const openSystem = useCallback(
    (s: SystemGroup) => go(s.parts.length === 1 ? { part: s.parts[0]! } : { system: s.id }),
    [go],
  );
  const open = useCallback((at: NeighbourRow["open"]) => go(at), [go]);
  const clear = useCallback(() => onStateChange(WHOLE_SYSTEM, !drawn), [onStateChange, drawn]);
  // For a control that goes away with the answer it clears, so the focus is not lost with it.
  const leave = useCallback(() => {
    clear();
    root.current?.focus({ preventScroll: true });
  }, [root, clear]);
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

export function SystemPage({ graph = NO_GRAPH, runView, state, onStateChange, loadRoutes, evidence, copy = SYSTEM_PAGE_COPY, ...host }: SystemPageProps) {
  const root = useRef<HTMLDivElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const width = useWidth(root);
  const view = useMemo(() => (runView ? buildRunSystemView(runView, graph) : buildSystemView(graph)), [runView, graph]);
  const drawing = useMemo(() => drawSystem(view, width), [view, width]);
  const { part, system, missing } = chosenIn(view, state);
  const { go, show, openSystem, open, clear, leave, pick } = useMoves(root, state, onStateChange, drawing !== null);
  useKeys(searchBox, () => {
    if (!state.part && !state.system) return false;
    clear();
    return true;
  });
  const search = useSystemMapSearch(graph, view, pick, loadRoutes);
  const nameOf = useCallback((id: string) => view.byId.get(id)?.label ?? id, [view]);
  const chosen = part ?? system;
  const selected = part?.id ?? null;
  // An open system stands in for the drawing, and lists stand in for one that does not fit.
  const drawn = system ? null : drawing;
  const listed = !drawn && !chosen;

  return (
    <div ref={root} tabIndex={-1} className="flex flex-col gap-6 outline-none">
      <SystemMapSearch search={search} inputRef={searchBox} copy={copy} name={nameOf} />
      {!drawn && chosen && <Trail part={part} view={view} onAll={leave} onSystem={openSystem} copy={copy} />}
      {missing && <p className={NOTE}>{copy.gone}</p>}

      {drawn && (
        <WholeDrawing drawing={drawn} view={view} selected={selected} evidence={evidence} onSelect={(id) => go({ part: id }, true)} onClear={clear} copy={copy} />
      )}
      {!drawn && <Surroundings part={part} system={system} view={view} onOpen={open} copy={copy} />}
      {part && (
        <SystemAnswers
          key={part.id}
          {...host}
          part={part}
          view={view}
          graph={graph}
          openWith={state.with && (view.byId.has(state.with) ? state.with : (view.byService.get(state.with)?.[0]?.id ?? null))}
          onOpenWith={(partner) => onStateChange({ part: part.id, with: partner, system: null }, false)}
          onShow={show}
          onClear={leave}
          copy={copy}
        />
      )}
      {listed && <SystemsList view={view} width={width} onOpen={openSystem} copy={copy} />}
      <Parts view={view} system={system} selected={selected} onShow={show} copy={copy} />
      {listed && <Gaps view={view} evidence={evidence} copy={copy} />}
      <p role="status" className="sr-only">
        {chosen ? copy.announcePart(chosen.label) : copy.announceAll}
      </p>
    </div>
  );
}

interface WholeDrawingProps {
  drawing: Drawing;
  view: SystemView;
  selected: string | null;
  evidence: GraphEvidence | null | undefined;
  onSelect: (id: string) => void;
  onClear: () => void;
  copy: SystemPageCopy;
}

/** The drawing with its key and, until a part is chosen, what was not found. Choosing the same part again clears it. */
function WholeDrawing({ drawing, view, selected, evidence, onSelect, onClear, copy }: WholeDrawingProps) {
  return (
    <div className="flex flex-col gap-3">
      <SystemDrawing drawing={drawing} view={view} selected={selected} onSelect={(id) => (id === selected ? onClear() : onSelect(id))} copy={copy} />
      <DrawingKey drawing={drawing} copy={copy} />
      {!selected && <Gaps view={view} evidence={evidence} copy={copy} />}
    </div>
  );
}

/** What stands in for a drawing that does not fit: why, and the systems to open. */
function SystemsList({ view, width, onOpen, copy }: { view: SystemView; width: number; onOpen: (s: SystemGroup) => void; copy: SystemPageCopy }) {
  // On a phone the screen is the reason, not the number of parts.
  const tooNarrow = useMemo(() => width < ASSUMED_WIDTH && drawSystem(view, ASSUMED_WIDTH) !== null, [view, width]);
  const systems = view.systems.filter((s) => s.parts.length > 1);
  return (
    <>
      {view.links.length > 0 && <p className={NOTE}>{tooNarrow ? copy.tooNarrow : systems.length > 0 ? copy.tooLarge : copy.tooLargeParts}</p>}
      {systems.length > 0 && <SystemsTable systems={systems} onOpen={onOpen} copy={copy} />}
    </>
  );
}

/** The table of every part, or of the open system's. */
function Parts({ view, system, ...rest }: { view: SystemView; system: SystemGroup | undefined; selected: string | null; onShow: (id: string) => void; copy: SystemPageCopy }) {
  const { copy } = rest;
  // An image that was not placed has nothing to say in a row; the note under the map names it.
  const parts = system ? system.parts.map((id) => view.byId.get(id)!) : view.parts.filter((p) => p.kind !== "unplaced");
  const all = parts.some(isShared) ? copy.allWithOthers : copy.allParts;
  return <PartsTable key={system?.id ?? ""} title={system ? copy.partsIn(system.label) : all} parts={parts} view={view} {...rest} />;
}

/** What was not found, in words, with how far the evidence reaches. */
function Gaps({ view, evidence, copy }: { view: SystemView; evidence: GraphEvidence | null | undefined; copy: SystemPageCopy }) {
  const { packagesOnly, notFound } = useMemo(() => unlinkedParts(view), [view]);
  const unplaced = view.parts.filter((p) => p.kind === "unplaced");
  // The parts nothing links to, or only packages do, are named above; the notice keeps the other reasons.
  const named: Record<string, boolean> = {
    isolated_services: notFound.length > 0,
    services_without_runtime_edge: packagesOnly.length > 0,
  };
  const reasons = evidence?.reasons.filter((r) => !named[r.code]) ?? [];
  const said = (r: GraphEvidence["reasons"][number]) =>
    r.code === "repos_without_contracts" && r.subjects.length ? copy.nothingRead(nameList(r.subjects, view, copy)) : r.message;
  const names = (parts: SystemPart[]) => nameList(parts.map((p) => p.id), view, copy);
  if (namesOnly(view)) return <p className={NOTE}>{copy.namesOnly}</p>;
  return (
    <div className="flex flex-col gap-1">
      {notFound.length > 0 && <p className={NOTE}>{copy.notFound(names(notFound))}</p>}
      {unplaced.length > 0 && <p className={NOTE}>{copy.notPlaced(nameList(unplaced.map((p) => p.id), view, copy, UNPLACED_NAMES))}</p>}
      {packagesOnly.length > 0 && <p className={NOTE}>{copy.packagesOnly(names(packagesOnly))}</p>}
      {view.notes.length > 0 && <p className={NOTE}>{view.notes.join(". ")}.</p>}
      <SystemMapEvidenceNotice evidence={evidence && { ...evidence, summary: reasons.map(said).join("; ") }} partialLabel={copy.evidencePartial} insufficientLabel={copy.evidenceInsufficient} />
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
