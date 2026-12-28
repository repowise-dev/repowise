"use client";

/**
 * The map with everything around it: its filters, the panel of the chosen
 * part beside it (under it on a phone), the steps of a trace, the key and the
 * zoom. What is chosen lives in the page; what is only looked at lives here.
 */

import { useMemo, useState, type ReactNode } from "react";
import { OUTSIDE, filterOptions, type MapFilter } from "./connections";
import { drawSystem, type Drawing } from "./draw-map";
import { drawRows } from "./draw-rows";
import { MapFilters } from "./map-filters";
import { MapKey, MapZoom } from "./map-key";
import { NOTE } from "./map-styles";
import type { SystemPageCopy } from "./page-copy";
import { SystemDrawing, type DrawnTrace } from "./system-drawing";
import { isOutside, nameList, type SystemView } from "./system-view";
import type { Measure } from "./text-fit";
import { TraceBar } from "./trace-bar";
import { stepsUpTo, type Trace, type TraceMode } from "./trace";
import { STAGE_PAD, useMapStage } from "./use-map-stage";

/** The panel beside the map. */
const PANEL = 348;
/** A vertical scroll bar, so that one that appears does not hide the last box. */
const SCROLL_BAR = 16;
/** Names a step lists; the panel has them all. */
const STEP_NAMES = 8;

export interface ShownTrace {
  mode: TraceMode;
  start: string;
  trace: Trace;
  at: number;
  /** What it reaches, or why it reaches nothing. */
  said: string;
}

export interface SystemCanvasProps {
  view: SystemView;
  /** Too many parts for boxes: each is a dot with its name. */
  dots: boolean;
  selected: string | null;
  filter: MapFilter;
  onFilter: (filter: MapFilter) => void;
  tracing: ShownTrace | null;
  onStep: (at: number) => void;
  onDone: () => void;
  onSelect: (id: string) => void;
  onClear: () => void;
  width: number;
  /** The panel fits beside the map. */
  wide: boolean;
  measure: Measure;
  /** The answers of the chosen part. */
  panel: ReactNode;
  search: ReactNode;
  copy: SystemPageCopy;
}

function toggled(set: ReadonlySet<string>, key: string): Set<string> {
  const next = new Set(set);
  if (!next.delete(key)) next.add(key);
  return next;
}

/** The drawing for what is chosen, traced and folded open. */
function useDrawing({ view, dots, selected, filter, tracing, onClear, width, wide, measure, copy }: SystemCanvasProps): { drawing: Drawing; fold: (band: string) => void } {
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const keep = useMemo(() => new Set([...(selected ? [selected] : []), ...(tracing?.trace.steps.flat() ?? [])]), [selected, tracing?.trace]);
  // An outside system that is chosen needs its box.
  const outside = selected !== null && isOutside(view.byId.get(selected)!);
  const unfolded = useMemo(() => (outside ? new Set([...opened, OUTSIDE]) : opened), [opened, outside]);
  const first = useMemo(() => new Set(tracing ? tracing.trace.steps.flat() : view.links.filter((l) => l.user === selected).map((l) => l.provider)), [view, selected, tracing?.trace]);
  const fold = (band: string) => {
    setOpened(toggled(unfolded, band));
    if (outside && band === OUTSIDE) onClear();
  };
  // The panel's room is always left free, so that choosing a part moves no box.
  // Among dots, a folded band grows by the parts the chosen one touches.
  const room = Math.max(240, width - 2 * STAGE_PAD - 2 - (wide ? PANEL + SCROLL_BAR : 0));
  const drawing = useMemo(() => (dots ? drawRows : drawSystem)(view, { filter, room, measure, copy, opened: unfolded, keep, first }), [dots, view, filter, room, measure, copy, unfolded, keep, first]);
  return { drawing, fold };
}

export function SystemCanvas(props: SystemCanvasProps) {
  const { view, dots, selected, filter, onFilter, tracing, onStep, onDone, onSelect, onClear, wide, panel, search, copy } = props;
  const { drawing, fold } = useDrawing(props);
  const stage = useMapStage(drawing.layout, selected);
  const options = useMemo(() => filterOptions(view, copy, dots), [view, copy, dots]);
  const trace = useMemo<DrawnTrace | null>(() => tracing && { mode: tracing.mode, start: tracing.start, reached: stepsUpTo(tracing.trace, tracing.at) }, [tracing]);
  const tall = Math.ceil(drawing.layout.height * 1.1) + 2 * STAGE_PAD;
  const height = wide ? `clamp(420px, ${tall}px, max(520px, calc(100dvh - 19rem)))` : `clamp(260px, ${tall}px, 60dvh)`;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col-reverse gap-x-8 gap-y-3 lg:flex-row lg:items-start lg:justify-between">
        <MapFilters options={options} filter={filter} onChange={onFilter} copy={copy} />
        <div className="w-full shrink-0 lg:w-[300px]">{search}</div>
      </div>
      <div data-map className={wide ? "flex overflow-hidden rounded-lg border border-[var(--color-border-default)]" : "flex flex-col overflow-hidden rounded-lg border border-[var(--color-border-default)]"}>
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="relative" style={{ height }}>
            <SystemDrawing drawing={drawing} stage={stage} selected={selected} trace={trace} onSelect={onSelect} onClear={onClear} onFold={fold} copy={copy} />
            {drawing.bands.length === 0 && <p className={`${NOTE} pointer-events-none absolute inset-0 m-0 grid place-items-center p-6 text-center`}>{copy.allHidden}</p>}
          </div>
          {tracing && <Steps tracing={tracing} view={view} onStep={onStep} onDone={onDone} copy={copy} />}
        </div>
        {panel && (
          <Panel wide={wide} part={selected}>
            {panel}
          </Panel>
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <MapKey drawing={drawing} copy={copy} />
        <MapZoom stage={stage} copy={copy} />
      </div>
    </div>
  );
}

function Panel({ wide, part, children }: { wide: boolean; part: string | null; children: ReactNode }) {
  if (!wide) return <div className="border-t border-[var(--color-border-default)] p-4">{children}</div>;
  return (
    <div className="relative shrink-0 border-l border-[var(--color-border-default)]" style={{ width: PANEL }}>
      {/* Another part starts at its top. */}
      <div key={part} className="absolute inset-0 overflow-y-auto p-4">
        {children}
      </div>
    </div>
  );
}

function Steps({ tracing: { mode, start, trace, at, said }, view, onStep, onDone, copy }: { tracing: ShownTrace; view: SystemView } & Pick<SystemCanvasProps, "onStep" | "onDone" | "copy">) {
  const name = view.byId.get(start)!.label;
  const last = trace.steps.length - 1;
  return (
    <TraceBar
      title={mode === "change" ? copy.traceChange(name) : copy.traceRequest(name)}
      names={last > 0 ? nameList(trace.steps[at]!, view, copy, STEP_NAMES) : null}
      empty={said}
      at={at}
      last={last}
      onStep={onStep}
      onDone={onDone}
      copy={copy}
    />
  );
}
