"use client";

/**
 * The drawing: boxes and lines at real size, laid out by `system-layout`.
 * Selecting a box colours it and its lines and fades the rest; the boxes
 * beside it then say what the link is.
 */

import { useEffect, useMemo, useRef } from "react";
import { cn } from "../../lib/cn";
import type { SystemPageCopy } from "./page-copy";
import { BOX_HEIGHT, BOX_WIDTH, layoutSystem, type LayoutLine, type SystemLayout } from "./system-layout";
import { linkFrom, linkTo, type SystemLink, type SystemPart, type SystemView } from "./system-view";
import { linkWords } from "./link-words";

interface DrawnLine extends LayoutLine {
  links: SystemLink[];
}

export interface Drawing {
  layout: SystemLayout;
  lines: ReadonlyMap<string, DrawnLine>;
}

/** The drawing of every linked part, or null when it does not fit `room` pixels at a readable size. */
export function drawSystem(view: SystemView, room: number): Drawing | null {
  const lines = new Map<string, DrawnLine>();
  for (const link of view.links) {
    const [from, to] = [linkFrom(link), linkTo(link)];
    const id = `${from}->${to}`;
    const line = lines.get(id) ?? { id, from, to, links: [] };
    line.links.push(link);
    lines.set(id, line);
  }
  const ends = new Set([...lines.values()].flatMap((l) => [l.from, l.to]));
  const layout = layoutSystem(
    view.parts.filter((p) => ends.has(p.id)).map((p) => p.id),
    [...lines.values()],
    room,
  );
  return layout && { layout, lines };
}

/** A line is only likely when every link behind it is. */
function isLikely(line: DrawnLine): boolean {
  return line.links.every((l) => l.edges.every((e) => e.match_type === "candidate"));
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
  const near = useMemo(() => {
    const words = new Map<string, string>();
    if (!selected) return words;
    for (const line of lines.values()) {
      if (line.from !== selected && line.to !== selected) continue;
      const other = line.from === selected ? line.to : line.from;
      const said = line.links.map((l) => linkWords(l, copy)).join(", ");
      words.set(other, words.has(other) ? `${words.get(other)}, ${said}` : said);
    }
    return words;
  }, [lines, selected, copy]);
  const boxes = useMemo(
    () =>
      [...layout.boxes]
        .map(([id, at]) => ({ part: view.byId.get(id)!, ...at }))
        .sort((a, b) => a.x - b.x || a.y - b.y),
    [layout, view],
  );
  const repos = new Set(boxes.map((b) => b.part.repo)).size;

  // A drawing wider than a narrowed window scrolls in its frame; keep the selected box in it.
  useEffect(() => {
    const at = selected ? layout.boxes.get(selected) : undefined;
    const box = frame.current;
    if (at && box) box.scrollLeft = at.x + BOX_WIDTH / 2 - box.clientWidth / 2;
  }, [selected, layout]);

  return (
    <div ref={frame} role="group" aria-label={copy.mapLabel} className="overflow-x-auto border-y border-[var(--color-border-default)]">
      <div className="relative mx-auto" style={{ width: layout.width, height: layout.height }}>
        <svg width={layout.width} height={layout.height} aria-hidden className="pointer-events-none absolute inset-0">
          <defs>
            <Marker id="system-arrow" color={LINE} />
            <Marker id="system-arrow-on" color={ACCENT} />
          </defs>
          {layout.lines.map(({ id, path, reversed }) => {
            const line = lines.get(id)!;
            const on = selected !== null && (line.from === selected || line.to === selected);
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
                {...(reversed ? { markerStart: marker } : { markerEnd: marker })}
              />
            );
          })}
        </svg>
        {boxes.map(({ part, x, y }) => (
          <Box
            key={part.id}
            part={part}
            kind={copy.kind(part.kind)}
            style={{ left: x, top: y, width: BOX_WIDTH, height: BOX_HEIGHT }}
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
  if (repos > 1 && part.name !== part.repo) return copy.inRepo(part.repo);
  return part.provides > 0 ? copy.serves(part.provides) : copy.kind(part.kind);
}

/** Past this many characters a name takes the smaller size, so it stays whole. */
const LONG_NAME = 16;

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
      title={part.label}
      style={style}
      className={cn(
        "absolute flex cursor-pointer flex-col justify-center rounded-md border border-[var(--color-border-hover)] bg-[var(--color-bg-surface)] px-2 text-left leading-tight hover:bg-[var(--color-bg-elevated)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-focus-ring)]",
        pressed && "outline outline-2 outline-offset-2 outline-[var(--color-accent-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] focus-visible:ring-offset-[5px] focus-visible:ring-offset-[var(--color-bg-root)] focus-visible:outline-[var(--color-accent-primary)]",
        faded && "opacity-45",
      )}
    >
      <span className={cn("block w-full truncate font-semibold text-[var(--color-text-primary)]", part.name.length > LONG_NAME ? "text-xs" : "text-[15px]")}>{part.name}</span>
      <span className="block w-full truncate text-xs text-[var(--color-text-secondary)]">{detail}</span>
    </button>
  );
}

/** What the dashes mean, said only when the drawing has some. */
export function DrawingKey({ drawing, copy }: { drawing: Drawing; copy: SystemPageCopy }) {
  if (![...drawing.lines.values()].some(isLikely)) return null;
  return (
    <p className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-[var(--color-text-secondary)]">
      {[copy.exact, copy.candidate].map((label, i) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <svg width="22" height="4" aria-hidden>
            <path d="M0 2H22" stroke={LINE} strokeWidth="1.5" strokeDasharray={i ? "5 4" : undefined} />
          </svg>
          {label}
        </span>
      ))}
    </p>
  );
}
