/** What the lines of the map mean, only for the kinds it shows, and its zoom. */

import { Minus, Plus } from "lucide-react";
import { connectionCounts, isLikely } from "./connections";
import type { Drawing } from "./draw-map";
import type { SystemPageCopy } from "./page-copy";
import { LIKELY_DASH, ROLE_DASH } from "./system-drawing";
import { RUN_ROLES } from "./system-view";
import type { MapStage } from "./use-map-stage";

export function MapKey({ drawing, copy }: { drawing: Drawing; copy: SystemPageCopy }) {
  const lines = [...drawing.lines.values()];
  const has = (role: string) => lines.some((l) => l.role === role);
  const counted = lines.some((l) => (l.role === "calls" || l.role === "data") && connectionCounts(l).there > 0);
  const key = [
    { label: copy.keyLine, shown: counted },
    { label: copy.keyMessage, shown: has("messages"), dots: true },
    { label: copy.candidate, shown: lines.some(isLikely), dash: LIKELY_DASH },
    { label: copy.keyPackage, shown: has("packages"), dash: ROLE_DASH.packages },
    { label: copy.keyTable, shown: has("tables"), dash: ROLE_DASH.tables },
    { label: copy.keyHistory, shown: has("history"), dash: ROLE_DASH.history },
  ].filter((k) => k.shown);
  // Only a run-time link has a direction to miss.
  const undirected = lines.some((l) => l.arrows === "none" && RUN_ROLES.includes(l.role));
  if (!key.length && !drawing.dots) return null;
  return (
    <p className="m-0 flex flex-wrap gap-x-5 gap-y-1 text-xs text-[var(--color-text-secondary)]">
      {key.map(({ label, dash, dots }) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <svg width="30" height="8" aria-hidden className="shrink-0" fill="none" stroke="var(--color-text-tertiary)">
            <path d="M0 4H30" strokeWidth="1.6" strokeDasharray={dash} />
            {dots && <path d="M4 4H28" strokeWidth="5" strokeDasharray="0 9" strokeLinecap="round" />}
          </svg>
          {label}
        </span>
      ))}
      {undirected && <span>{copy.noDirection}</span>}
      {drawing.dots && <span>{copy.keyDot}</span>}
      {drawing.crowded && <span>{copy.keyCrowded}</span>}
    </p>
  );
}

const ZOOM =
  "inline-flex h-7 min-w-7 cursor-pointer items-center justify-center rounded-sm px-1.5 text-xs font-medium text-[var(--color-text-primary)] hover:bg-[var(--color-bg-wash-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] pointer-coarse:h-10 pointer-coarse:min-w-10";

export function MapZoom({ stage, copy }: { stage: MapStage; copy: SystemPageCopy }) {
  return (
    <div className="flex shrink-0 items-center rounded-md bg-[var(--color-bg-wash)]">
      <button type="button" aria-label={copy.zoomOut} title={copy.zoomOut} onClick={stage.zoomOut} className={ZOOM}>
        <Minus size={14} aria-hidden />
      </button>
      <button type="button" aria-label={copy.zoomIn} title={copy.zoomIn} onClick={stage.zoomIn} className={ZOOM}>
        <Plus size={14} aria-hidden />
      </button>
      <button type="button" onClick={stage.fit} className={ZOOM}>
        {copy.zoomFit}
      </button>
    </div>
  );
}
