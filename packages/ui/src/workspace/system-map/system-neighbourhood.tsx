"use client";

/**
 * One system or part with its direct neighbours, folded by system: who uses
 * it on the left, what it uses on the right. Shown where the whole drawing
 * would not fit. The lists are the content; the wires only join them.
 */

import { useState } from "react";
import { neighbourWords } from "./link-words";
import type { SystemPageCopy } from "./page-copy";
import { NOTE } from "./system-answers";
import { MICRO_LABEL } from "./system-map-filters";
import type { NeighbourRow, Neighbours } from "./system-view";

/** Rows a side lists before "Show more". */
const SIDE_ROWS = 10;
const ROW_HEIGHT = 36;
/** The side's title above its rows. */
const TITLE_HEIGHT = 28;
const WIRE_WIDTH = 72;

export interface SystemNeighbourhoodProps {
  title: string;
  /** A system's box heads the page; a part's repeats the heading of its answers, so it is plain text. */
  heading: boolean;
  detail: string;
  usedBy: Neighbours;
  uses: Neighbours;
  onOpen: (target: NeighbourRow["open"]) => void;
  copy: SystemPageCopy;
}

export function SystemNeighbourhood({ title, heading, detail, usedBy, uses, onOpen, copy }: SystemNeighbourhoodProps) {
  const Title = heading ? "h2" : "p";
  const left = useSide(usedBy);
  const right = useSide(uses);
  const height = Math.max(left.height, right.height, 3 * ROW_HEIGHT);
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-1 items-center gap-5 md:grid-cols-[minmax(0,1fr)_72px_minmax(180px,230px)_72px_minmax(0,1fr)] md:gap-0">
        <Side side={left} title={usedBy.rows.length ? (heading ? copy.usedByCount(usedBy.rows.length, usedBy.parts) : copy.usedByParts(usedBy.parts)) : copy.usedByNone} onOpen={onOpen} copy={copy} />
        <Wires count={left.lines} height={height} from="left" />
        <div className="order-first rounded-md border border-[var(--color-border-hover)] bg-[var(--color-bg-surface)] px-4 py-3 md:order-none">
          <Title tabIndex={-1} className="text-lg font-semibold leading-snug text-[var(--color-text-primary)] outline-none [overflow-wrap:anywhere]">
            {title}
          </Title>
          <p className="mt-1 text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">{detail}</p>
        </div>
        <Wires count={right.lines} height={height} from="right" />
        <Side side={right} title={uses.rows.length ? (heading ? copy.usesCount(uses.rows.length, uses.parts) : copy.usesParts(uses.parts)) : copy.usesNone} onOpen={onOpen} copy={copy} />
      </div>
      <p className={NOTE}>{copy.neighbourNote}</p>
    </div>
  );
}

interface SideState {
  rows: NeighbourRow[];
  hidden: number;
  all: boolean;
  toggle: () => void;
  /** Rows plus the "Show more" row: one wire each. */
  lines: number;
  height: number;
}

function useSide({ rows }: Neighbours): SideState {
  const [all, setAll] = useState(false);
  const hidden = Math.max(rows.length - SIDE_ROWS, 0);
  const shown = all ? rows : rows.slice(0, SIDE_ROWS);
  const lines = shown.length + (hidden ? 1 : 0);
  return { rows: shown, hidden, all, toggle: () => setAll(!all), lines, height: TITLE_HEIGHT + lines * ROW_HEIGHT };
}

const ROW =
  "flex w-full cursor-pointer items-center justify-between gap-3 border-b border-[var(--color-border-default)] px-1.5 text-left hover:bg-[var(--color-bg-elevated)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-focus-ring)]";

function Side({ side, title, onOpen, copy }: { side: SideState; title: string; onOpen: SystemNeighbourhoodProps["onOpen"]; copy: SystemPageCopy }) {
  return (
    <section aria-label={title} className="min-w-0">
      <h3 className={MICRO_LABEL} style={{ height: TITLE_HEIGHT }}>
        {title}
      </h3>
      <ul className="m-0 list-none p-0">
        {side.rows.map((row) => (
          <li key={JSON.stringify(row.open)}>
            <button type="button" onClick={() => onOpen(row.open)} title={row.label} className={ROW} style={{ height: ROW_HEIGHT }}>
              <span className="min-w-0 truncate text-[15px] text-[var(--color-text-primary)]">{row.label}</span>
              <span className="shrink-0 text-xs tabular-nums text-[var(--color-text-secondary)]">{neighbourWords(row, copy)}</span>
            </button>
          </li>
        ))}
        {side.hidden > 0 && (
          <li>
            <button type="button" onClick={side.toggle} className={`${ROW} text-xs font-medium text-[var(--color-accent-primary)]`} style={{ height: ROW_HEIGHT }}>
              {side.all ? copy.showFewer : copy.showMore(side.hidden)}
            </button>
          </li>
        )}
      </ul>
    </section>
  );
}

/** One wire per row, from the middle of the row to the box. Both sides are centred on the box. */
function Wires({ count, height, from }: { count: number; height: number; from: "left" | "right" }) {
  const top = (height - TITLE_HEIGHT - count * ROW_HEIGHT) / 2 + TITLE_HEIGHT;
  const [row, box] = from === "left" ? [0, WIRE_WIDTH] : [WIRE_WIDTH, 0];
  const bend = WIRE_WIDTH / 2;
  return (
    <svg width={WIRE_WIDTH} height={height} aria-hidden className="hidden md:block">
      {Array.from({ length: count }, (_, i) => {
        const y = top + (i + 0.5) * ROW_HEIGHT;
        return <path key={i} d={`M${row} ${y}C${bend} ${y} ${bend} ${height / 2} ${box} ${height / 2}`} fill="none" stroke="var(--color-text-tertiary)" strokeWidth="1.25" />;
      })}
    </svg>
  );
}
