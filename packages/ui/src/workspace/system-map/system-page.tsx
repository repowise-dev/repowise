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
import type { GraphEvidence, SystemGraph } from "@repowise-dev/types/workspace";
import { claimCommandPaletteShortcut } from "../../lib/command-palette-scope";
import { SYSTEM_PAGE_COPY, type SystemPageCopy } from "./page-copy";
import { WHOLE_SYSTEM, type SystemPageState } from "./page-state";
import type { SearchHit, SystemMapRouteLoader } from "./search-index";
import { shortcutFor } from "./shortcuts";
import { NOTE, SystemAnswers, TEXT_LINK, nameList, type SystemPageHost } from "./system-answers";
import { DrawingKey, SystemDrawing, drawSystem } from "./system-drawing";
import { SystemMapEvidenceNotice } from "./system-map-evidence-notice";
import { SystemMapSearch } from "./system-map-search";
import { SystemNeighbourhood } from "./system-neighbourhood";
import { PartsTable, SystemsTable } from "./system-tables";
import { buildSystemView, neighbours, unlinkedParts, type NeighbourRow, type SystemGroup, type SystemPart, type SystemView } from "./system-view";
import { useSystemMapSearch } from "./use-system-map-search";

export interface SystemPageProps extends SystemPageHost {
  graph: SystemGraph;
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

export function SystemPage({ graph, state, onStateChange, loadRoutes, evidence, copy = SYSTEM_PAGE_COPY, ...host }: SystemPageProps) {
  const root = useRef<HTMLDivElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const width = useWidth(root);
  const view = useMemo(() => buildSystemView(graph), [graph]);
  const drawing = useMemo(() => drawSystem(view, width), [view, width]);
  // On a phone the screen is the reason, not the number of parts.
  const tooNarrow = useMemo(() => !drawing && width < ASSUMED_WIDTH && drawSystem(view, ASSUMED_WIDTH) !== null, [drawing, view, width]);

  const part = state.part ? view.byId.get(state.part) : undefined;
  const system = state.system ? view.systemById.get(state.system) : undefined;
  const missing = (state.part && !part) || (state.system && !system) ? (state.part ?? state.system) : null;

  // A choice made away from the drawing brings its answer into view and takes the focus there.
  const goToAnswer = useRef(false);
  const go = useCallback(
    (next: Partial<SystemPageState>, stay = false) => {
      goToAnswer.current = !stay;
      onStateChange({ ...WHOLE_SYSTEM, ...next }, !drawing);
    },
    [onStateChange, drawing],
  );
  useEffect(() => {
    if (!goToAnswer.current) return;
    goToAnswer.current = false;
    const answer = root.current?.querySelector<HTMLElement>("h2[tabindex]");
    answer?.focus({ preventScroll: true });
    // Under a drawing the answer starts far down the page.
    if (drawing && state.part) answer?.scrollIntoView?.({ block: "center" });
    else root.current?.scrollIntoView?.({ block: "start" });
  }, [state.part, state.system, state.with, drawing]);

  const show = useCallback((id: string) => go({ part: id }), [go]);
  const openSystem = useCallback(
    (s: SystemGroup) => go(s.parts.length === 1 ? { part: s.parts[0]! } : { system: s.id }),
    [go],
  );
  const open = useCallback((at: NeighbourRow["open"]) => go(at), [go]);
  const clear = useCallback(() => onStateChange(WHOLE_SYSTEM, !drawing), [onStateChange, drawing]);
  // For a control that goes away with the answer it clears, so the focus is not lost with it.
  const leave = useCallback(() => {
    clear();
    root.current?.focus({ preventScroll: true });
  }, [clear]);
  useKeys(searchBox, () => {
    if (!state.part && !state.system) return false;
    clear();
    return true;
  });

  const pick = useCallback(
    (hit: SearchHit) => {
      if (hit.kind === "group") go({ system: hit.id });
      else if (hit.kind === "service") go({ part: hit.id });
      else go({ part: hit.provider, with: hit.consumer });
    },
    [go],
  );
  const search = useSystemMapSearch(graph, pick, loadRoutes);
  const nameOf = useCallback((id: string) => view.byId.get(id)?.label ?? id, [view]);

  const tableParts = system ? system.parts.map((id) => view.byId.get(id)!) : view.parts;
  return (
    <div ref={root} tabIndex={-1} className="flex flex-col gap-6 outline-none">
      <SystemMapSearch search={search} inputRef={searchBox} copy={copy} name={nameOf} />
      {/* A part picked on the drawing is cleared beside its name. */}
      {(system || (!drawing && part)) && <Trail part={part} view={view} onAll={leave} onSystem={openSystem} copy={copy} />}
      {missing && <p className={NOTE}>{copy.gone(missing)}</p>}

      {drawing && !system && (
        <div className="flex flex-col gap-3">
          <SystemDrawing drawing={drawing} view={view} selected={part?.id ?? null} onSelect={(id) => (id === part?.id ? clear() : go({ part: id }, true))} copy={copy} />
          <DrawingKey drawing={drawing} copy={copy} />
          {!part && <Gaps view={view} evidence={evidence} copy={copy} />}
        </div>
      )}
      {system && <SystemHood system={system} view={view} onOpen={open} copy={copy} />}
      {!drawing && part && (
        // The answers below list the same neighbours, so a phone skips the picture of them.
        <div className="hidden md:block">
          <PartHood part={part} view={view} onOpen={open} copy={copy} />
        </div>
      )}
      {part && (
        <SystemAnswers
          key={part.id}
          {...host}
          part={part}
          view={view}
          graph={graph}
          openWith={state.with}
          onOpenWith={(partner) => onStateChange({ part: part.id, with: partner, system: null }, false)}
          onShow={show}
          onClear={leave}
          copy={copy}
        />
      )}
      {!drawing && !part && !system && (
        <>
          {view.links.length > 0 && <p className={NOTE}>{tooNarrow ? copy.tooNarrow : copy.tooLarge}</p>}
          {view.systems.some((s) => s.parts.length > 1) && (
            <SystemsTable systems={view.systems.filter((s) => s.parts.length > 1)} onOpen={openSystem} copy={copy} />
          )}
        </>
      )}
      <PartsTable
        key={system?.id ?? ""}
        title={system ? copy.partsIn(system.label) : copy.allParts}
        parts={tableParts}
        view={view}
        selected={part?.id ?? null}
        onShow={show}
        copy={copy}
      />
      {!drawing && !part && !system && <Gaps view={view} evidence={evidence} copy={copy} />}
      <p role="status" className="sr-only">
        {part ? copy.announcePart(part.label) : system ? copy.announcePart(system.label) : copy.announceAll}
      </p>
    </div>
  );
}

/** What was not found, in words, with how far the evidence reaches. */
function Gaps({ view, evidence, copy }: { view: SystemView; evidence: GraphEvidence | null | undefined; copy: SystemPageCopy }) {
  const { packagesOnly, notFound } = useMemo(() => unlinkedParts(view), [view]);
  // The parts nothing links to are named above; the notice keeps the other reasons.
  const reasons = evidence?.reasons.filter((r) => r.code !== "isolated_services" || !notFound.length) ?? [];
  const said = (r: GraphEvidence["reasons"][number]) =>
    r.code === "repos_without_contracts" && r.subjects.length ? copy.nothingRead(nameList(r.subjects, view, copy)) : r.message;
  const names = (parts: SystemPart[]) => nameList(parts.map((p) => p.id), view, copy);
  return (
    <div className="flex flex-col gap-1">
      {notFound.length > 0 && <p className={NOTE}>{copy.notFound(names(notFound))}</p>}
      {packagesOnly.length > 0 && <p className={NOTE}>{copy.packagesOnly(names(packagesOnly))}</p>}
      <SystemMapEvidenceNotice evidence={evidence && { ...evidence, summary: reasons.map(said).join("; ") }} partialLabel={copy.evidencePartial} insufficientLabel={copy.evidenceInsufficient} />
    </div>
  );
}

function Trail({ part, view, onAll, onSystem, copy }: { part: SystemPart | undefined; view: SystemView; onAll: () => void; onSystem: (s: SystemGroup) => void; copy: SystemPageCopy }) {
  const system = part ? view.systemById.get(part.system) : undefined;
  return (
    <nav aria-label={copy.allSystems} className="-mb-3 flex flex-wrap gap-x-1.5 text-xs">
      <button type="button" onClick={onAll} className={TEXT_LINK}>
        {copy.allSystems}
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
  const repos = new Set(system.parts.map((id) => rest.view.byId.get(id)!.repo)).size;
  return <Hood heading ids={system.parts} title={system.label} detail={rest.copy.systemSize(system.parts.length, repos)} {...rest} />;
}

function PartHood({ part, ...rest }: HoodProps & { part: SystemPart }) {
  const ids = useMemo(() => [part.id], [part.id]);
  return <Hood heading={false} ids={ids} title={part.name} detail={part.name === part.repo ? rest.copy.kind(part.kind) : rest.copy.inRepo(part.repo)} {...rest} />;
}
