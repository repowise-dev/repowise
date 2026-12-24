"use client";

/**
 * The drawing: boxes and lines at real size, laid out by `system-layout`.
 * Selecting a box colours it and its lines and fades the rest; the boxes
 * beside it then say what the link is.
 */

import { useEffect, useMemo, useRef } from "react";
import { cn } from "../../lib/cn";
import type { SystemPageCopy } from "./page-copy";
import { BOX_HEIGHT, layoutSystem, type LayoutLine, type SystemLayout } from "./system-layout";
import { countRepos, folderBeside, type SystemLink, type SystemPart, type SystemView } from "./system-view";
import { linkWords, placeWords, providesWords } from "./link-words";

interface DrawnLine extends LayoutLine {
  links: SystemLink[];
}

export interface Drawing {
  layout: SystemLayout;
  lines: ReadonlyMap<string, DrawnLine>;
}

/** Pixels one character of a name takes on average, and the room beside it. */
const NAME_CHAR = 9;
const NAME_SIDES = 18;

/** The drawing of every linked part, or null when it does not fit `room` pixels at a readable size. */
export function drawSystem(view: SystemView, room: number): Drawing | null {
  const lines = new Map<string, DrawnLine>();
  for (const link of view.links) {
    const { from, to } = link;
    const id = `${from}->${to}`;
    const line = lines.get(id) ?? { id, from, to, links: [] };
    line.links.push(link);
    lines.set(id, line);
  }
  const ends = new Set([...lines.values()].flatMap((l) => [l.from, l.to]));
  const drawn = view.parts.filter((p) => ends.has(p.id));
  const longest = Math.max(0, ...drawn.map((p) => p.name.length));
  const layout = layoutSystem(
    drawn.map((p) => p.id),
    [...lines.values()].map((l) => ({ ...l, arrows: arrowsOf(l) })),
    room,
    longest * NAME_CHAR + NAME_SIDES,
  );
  return layout && { layout, lines };
}

/** A line is only likely when every link behind it is. */
function isLikely(line: DrawnLine): boolean {
  return line.links.every((l) => l.facts.every((f) => f.likely));
}

/** The line points at `to`, at both ends, or at neither when no link behind it says which way. */
function arrowsOf(line: DrawnLine): SystemLink["arrows"] {
  if (line.links.some((l) => l.arrows === "both")) return "both";
  return line.links.some((l) => l.arrows === "to") ? "to" : "none";
}

const ARROW = "M0 0L8 4L0 8z";

function Marker({ id, color }: { id: string; color: string }) {
  return (
    <marker id={id} viewBox="0 0 8 8" refX="2" refY="4" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" orient="auto-start-reverse">
      <path d={ARROW} fill={color} />
    </marker>
  );
}

const LINE = "var(--color-text-tertiary)";
const ACCENT = "var(--color-accent-primary)";

const touches = (line: DrawnLine, id: string | null) => id !== null && (line.from === id || line.to === id);

/** What links each direct neighbour of the selected part to it, in words. */
function wordsOnNeighbours(lines: Drawing["lines"], selected: string | null, copy: SystemPageCopy): Map<string, string> {
  const words = new Map<string, string>();
  for (const line of lines.values()) {
    if (!touches(line, selected)) continue;
    const other = line.from === selected ? line.to : line.from;
    const said = line.links.map((l) => linkWords(l, copy)).join(", ");
    words.set(other, words.has(other) ? `${words.get(other)}, ${said}` : said);
  }
  return words;
}

/** Every line, the selected part's in the accent and the rest behind them. */
function Lines({ drawing: { layout, lines }, selected }: { drawing: Drawing; selected: string | null }) {
  return (
    <svg width={layout.width} height={layout.height} aria-hidden className="pointer-events-none absolute inset-0">
      <defs>
        <Marker id="system-arrow" color={LINE} />
        <Marker id="system-arrow-on" color={ACCENT} />
      </defs>
      {layout.lines.map(({ id, path, startArrow, endArrow }) => {
        const line = lines.get(id)!;
        const on = touches(line, selected);
        const marker = `url(#system-arrow${on ? "-on" : ""})`;
        return (
          <path
            key={id}
            d={path}
            fill="none"
            stroke={on ? ACCENT : LINE}
            strokeWidth={on ? 2 : 1.25}
            strokeDasharray={isLikely(line) ? "5 4" : undefined}
            opacity={selected && !on ? 0.25 : 1}
            markerStart={startArrow ? marker : undefined}
            markerEnd={endArrow ? marker : undefined}
          />
        );
      })}
    </svg>
  );
}

export interface SystemDrawingProps {
  drawing: Drawing;
  view: SystemView;
  selected: string | null;
  onSelect: (id: string) => void;
  copy: SystemPageCopy;
}

export function SystemDrawing({ drawing, view, selected: chosen, onSelect, copy }: SystemDrawingProps) {
  const { layout, lines } = drawing;
  // A part with no line is not drawn; choosing it leaves the drawing as it is.
  const selected = chosen && layout.boxes.has(chosen) ? chosen : null;
  const frame = useRef<HTMLDivElement>(null);
  const near = useMemo(() => wordsOnNeighbours(lines, selected, copy), [lines, selected, copy]);
  const boxes = useMemo(
    () =>
      [...layout.boxes]
        .map(([id, at]) => ({ part: view.byId.get(id)!, ...at }))
        .sort((a, b) => a.x - b.x || a.y - b.y),
    [layout, view],
  );
  const repos = countRepos(boxes.map((b) => b.part));

  // A drawing wider than a narrowed window scrolls in its frame; keep the selected box in it.
  useEffect(() => {
    const at = selected ? layout.boxes.get(selected) : undefined;
    const box = frame.current;
    if (at && box) box.scrollLeft = at.x + layout.boxWidth / 2 - box.clientWidth / 2;
  }, [selected, layout]);

  return (
    <div ref={frame} role="group" aria-label={copy.mapLabel} className="overflow-x-auto border-y border-[var(--color-border-default)]">
      <div className="relative mx-auto" style={{ width: layout.width, height: layout.height }}>
        <Lines drawing={drawing} selected={selected} />
        {boxes.map(({ part, x, y }) => (
          <Box
            key={part.id}
            part={part}
            kind={copy.kind(part.kind)}
            // A focused box may grow to show its name; the last column grows to the left, inside the drawing.
            style={{ ...(x + 2 * layout.boxWidth > layout.width ? { right: layout.width - x - layout.boxWidth } : { left: x }), top: y, minWidth: layout.boxWidth, height: BOX_HEIGHT }}
            detail={near.get(part.id) ?? boxDetail(part, repos, copy)}
            pressed={part.id === selected}
            faded={selected !== null && part.id !== selected && !near.has(part.id)}
            onClick={() => onSelect(part.id)}
          />
        ))}
      </div>
    </div>
  );
}

function boxDetail(part: SystemPart, repos: number, copy: SystemPageCopy): string {
  if (part.run?.noDeployFile) return copy.noDeployFile;
  if (!part.repo) return part.run?.what ? `${copy.kind(part.kind)}, ${part.run.what}` : copy.kind(part.kind);
  return placeWords(part, repos, copy) || providesWords(part, copy) || copy.kind(part.kind);
}

interface BoxProps {
  part: SystemPart;
  kind: string;
  style: React.CSSProperties;
  detail: string;
  pressed: boolean;
  faded: boolean;
  onClick: () => void;
}

function Box({ part, kind, style, detail, pressed, faded, onClick }: BoxProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={pressed}
      aria-label={`${part.label}, ${kind}, ${detail}`}
      title={[part.label, folderBeside(part)].filter(Boolean).join(", ")}
      style={style}
      className={cn(
        "absolute flex w-0 cursor-pointer flex-col justify-center rounded-md border border-[var(--color-border-hover)] bg-[var(--color-bg-surface)] px-2 text-left leading-tight hover:bg-[var(--color-bg-elevated)] focus-visible:z-10 focus-visible:w-max focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-focus-ring)]",
        pressed && "outline outline-2 outline-offset-2 outline-[var(--color-accent-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] focus-visible:ring-offset-[5px] focus-visible:ring-offset-[var(--color-bg-root)] focus-visible:outline-[var(--color-accent-primary)]",
        faded && "border-[var(--color-border-default)] bg-transparent",
      )}
    >
      <span className={cn("block w-full truncate text-[15px]", faded ? "text-[var(--color-text-secondary)]" : "font-semibold text-[var(--color-text-primary)]")}>{part.name}</span>
      <span className={cn("w-0 min-w-full text-xs text-[var(--color-text-secondary)]", part.run?.noDeployFile ? "line-clamp-2" : "block truncate")}>{detail}</span>
    </button>
  );
}

/** What the dashes and the missing arrow heads mean, said only when the drawing has some. */
export function DrawingKey({ drawing, copy }: { drawing: Drawing; copy: SystemPageCopy }) {
  const lines = [...drawing.lines.values()];
  const likely = lines.some(isLikely);
  const key = [
    { label: copy.exact, shown: likely, dash: undefined },
    { label: copy.candidate, shown: likely, dash: "5 4" },
    { label: copy.noDirection, shown: lines.some((l) => arrowsOf(l) === "none"), dash: undefined },
  ].filter((k) => k.shown);
  if (!key.length) return null;
  return (
    <p className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-[var(--color-text-secondary)]">
      {key.map(({ label, dash }) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <svg width="22" height="4" aria-hidden>
            <path d="M0 2H22" stroke={LINE} strokeWidth="1.5" strokeDasharray={dash} />
          </svg>
          {label}
        </span>
      ))}
    </p>
  );
}
