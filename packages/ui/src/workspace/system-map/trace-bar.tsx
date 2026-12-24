"use client";

/** The steps of a trace under the map: which step is shown, who it reaches, and the way on. */

import { Button } from "../../ui/button";
import type { SystemPageCopy } from "./page-copy";

export interface TraceBarProps {
  title: string;
  /** What this step reaches, in words; null for a trace that goes nowhere. */
  names: string | null;
  /** Said when nothing further on was found. */
  empty: string;
  at: number;
  last: number;
  onStep: (at: number) => void;
  onDone: () => void;
  copy: SystemPageCopy;
}

const STEP = "h-8 bg-[var(--color-bg-wash)] hover:bg-[var(--color-bg-wash-hover)]";

export function TraceBar({ title, names, empty, at, last, onStep, onDone, copy }: TraceBarProps) {
  return (
    <div role="region" aria-label={title} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-t border-[var(--color-border-default)] px-4 py-2.5">
      <div className="min-w-0 flex-1 basis-64" role="status">
        <p className="m-0 text-[15px] font-semibold text-[var(--color-text-primary)] [overflow-wrap:anywhere]">{title}</p>
        <p className="m-0 text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{names === null ? empty : at === 0 ? copy.traceStart : `${copy.traceStep(at, last)}: ${names}`}</p>
        {names !== null && <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{copy.stepsMissing}</p>}
      </div>
      <div className="flex shrink-0 gap-2">
        {last > 0 && (
          <>
            <Button size="sm" variant="ghost" className={STEP} disabled={at === 0} onClick={() => onStep(at - 1)}>
              {copy.traceBack}
            </Button>
            <Button size="sm" className="h-8" disabled={at === last} onClick={() => onStep(at + 1)}>
              {copy.traceNext}
            </Button>
          </>
        )}
        <Button size="sm" variant="ghost" className={STEP} onClick={onDone}>
          {copy.traceDone}
        </Button>
      </div>
    </div>
  );
}
