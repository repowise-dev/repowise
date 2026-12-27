"use client";

/**
 * The map: bands of parts from the front to the data, with a line for each
 * connection. Boxes are buttons over one layer of lines. The part under the
 * pointer or the chosen one lights its lines; a trace lights what it reached
 * and numbers the steps.
 */

import { memo, useId, useMemo, useState, type FocusEvent, type KeyboardEvent } from "react";
import { cn } from "../../lib/cn";
import { OUTSIDE, OUTSIDE_ROW, connectionCounts, isLikely, type Connection } from "./connections";
import { DOT_AT, DOT_DOWN, DOT_LINE, DOT_TEXT } from "./draw-rows";
import { DETAIL_LINE, ICON, ICON_GAP, NAME_LINE, TITLE_LINE, TITLE_TOP, type DrawnBand, type DrawnPart, type Drawing } from "./draw-map";
import { formatNumber } from "../../lib/format";
import { NODE_ICON, TEXT_LINK } from "./map-styles";
import type { SystemPageCopy } from "./page-copy";
import { PART_SHAPES } from "./part-shapes";
import { pathOf, placeLabels, type LaidLine, type Placed } from "./system-layout";
import type { LinkRole } from "./system-view";
import { STAGE_PAD, type MapStage } from "./use-map-stage";
import { wentOver, type TraceMode } from "./trace";

const LINE = "var(--color-text-tertiary)";
const INK = "var(--color-text-primary)";
/** Past this many lines, those at rest step back so that a lit one stands out. */
const MANY_LINES = 45;
/** Past this many lit lines, each is lighter. */
const MANY_LIT = 24;
/** Counts drawn at once; past this they are only in the panel. */
const MAX_LABELS = 14;

/** Dashes by kind of link. Calls and data are plain; a message also carries dots. */
export const ROLE_DASH: Partial<Record<LinkRole, string>> = { packages: "1.5 5", tables: "2 7", history: "10 4 2 4" };
export const LIKELY_DASH = "5 4";

const dashOf = (line: Connection) => (isLikely(line) ? LIKELY_DASH : ROLE_DASH[line.role]);

/** Thicker for more links, slowly. */
function strokeOf(line: Connection): number {
  const { there, back } = connectionCounts(line);
  return 1.2 + Math.log10(Math.max(1, there + back)) * 0.7;
}

/** The steps a trace has shown so far. */
export interface DrawnTrace {
  mode: TraceMode;
  start: string;
  reached: ReadonlyMap<string, number>;
}

export interface SystemDrawingProps {
  drawing: Drawing;
  stage: MapStage;
  selected: string | null;
  trace: DrawnTrace | null;
  onSelect: (id: string) => void;
  onClear: () => void;
  /** Open or fold a band that starts folded. */
  onFold: (band: string) => void;
  copy: SystemPageCopy;
}

interface Lit {
  parts: ReadonlySet<string>;
  lines: ReadonlySet<string>;
}

/** What stands out: the steps of a trace, or a part with its direct neighbours. */
function litBy(lines: Drawing["lines"], id: string | null, trace: DrawnTrace | null, chosen: string | null): Lit | null {
  if (trace) {
    const over = [...lines.values()].filter((l) => wentOver(l.links, trace.mode, trace.reached));
    return { parts: new Set(trace.reached.keys()), lines: new Set(over.map((l) => l.id)) };
  }
  if (!id) return null;
  const near = [...lines.values()].filter((l) => (l.from === id || l.to === id) && (!l.quiet || id === chosen));
  return { parts: new Set([id, ...near.flatMap((l) => l.links.flatMap((k) => [k.user, k.provider]))]), lines: new Set(near.map((l) => l.id)) };
}

export function SystemDrawing({ drawing, stage, selected: chosen, trace, onSelect, onClear, onFold, copy }: SystemDrawingProps) {
  const { layout, bands, lines, dots } = drawing;
  const [under, setUnder] = useState<string | null>(null);
  const selected = chosen && layout.boxes.has(chosen) ? chosen : null;
  const lit = useMemo(() => litBy(lines, under && layout.boxes.has(under) ? under : selected, trace, selected), [lines, layout, under, selected, trace]);
  const { zoom } = stage;

  return (
    <div
      ref={stage.ref}
      role="group"
      aria-label={copy.mapLabel}
      onPointerDown={stage.onPointerDown}
      onPointerMove={stage.onPointerMove}
      onClickCapture={(e) => {
        // The click that ends a drag chooses nothing. A key press, which has no click count, always does.
        if (stage.dragged() && e.detail > 0) e.stopPropagation();
      }}
      onClick={(e) => {
        const on = (e.target as HTMLElement).closest("button");
        if (!on && selected) onClear();
      }}
      onKeyDown={(e) => moveFocus(e, layout.boxes)}
      className="absolute inset-0 select-none overflow-auto"
    >
      <div className="flex min-h-full w-max min-w-full items-center justify-center" style={{ padding: STAGE_PAD }}>
        <div className="relative shrink-0" style={{ width: layout.width * zoom, height: layout.height * zoom }}>
          <div className="absolute left-0 top-0 origin-top-left" style={{ width: layout.width, height: layout.height, transform: `scale(${zoom})` }}>
            <Lines drawing={drawing} lit={lit} trace={trace} />
            {bands.map((band) => (
              <div key={band.key} role="group" aria-label={band.title ?? copy.bandServices}>
                <BandTitle band={band} width={layout.width} onFold={() => onFold(band.key)} copy={copy} />
                {band.row && <OutsideNames row={band.row} y={layout.boxes.get(OUTSIDE_ROW)!.y} lit={lit?.parts ?? null} onOpen={band.more ? () => onFold(band.key) : null} />}
                {inOrder(band.parts, layout.boxes).map(({ drawn, at }) => {
                  const { id } = drawn.part;
                  const props: PartProps = {
                    drawn,
                    at,
                    kind: copy.kind(drawn.part.kind),
                    pressed: id === (trace?.start ?? selected),
                    faded: lit !== null && !lit.parts.has(id),
                    step: trace?.reached.get(id) ?? 0,
                    copy,
                    onUnder: setUnder,
                    onSelect,
                  };
                  return dots ? <PartDot key={id} {...props} radius={dots.get(id)!} /> : <PartBox key={id} {...props} />;
                })}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** A band's boxes as they are read: row by row. */
function inOrder(parts: readonly DrawnPart[], boxes: ReadonlyMap<string, Placed>) {
  return parts.map((drawn) => ({ drawn, at: boxes.get(drawn.part.id)! })).sort((a, b) => a.at.y - b.at.y || a.at.x - b.at.x);
}

const ARROWS: Readonly<Record<string, [number, number]>> = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };

/** Arrow keys go to the nearest box that way. */
function moveFocus(e: KeyboardEvent<HTMLDivElement>, boxes: ReadonlyMap<string, Placed>) {
  const way = ARROWS[e.key];
  const from = boxes.get((e.target as HTMLElement).dataset.part ?? "");
  if (!way || !from) return;
  e.preventDefault();
  let best: { id: string; far: number } | null = null;
  for (const [id, to] of boxes) {
    if (id === OUTSIDE_ROW) continue;
    const [x, y] = [to.x + to.width / 2 - from.x - from.width / 2, to.y - from.y];
    const along = x * way[0] + y * way[1];
    if (along <= 4) continue;
    const far = along + 2.5 * Math.abs(x * way[1] + y * way[0]);
    if (!best || far < best.far) best = { id, far };
  }
  if (best) boxOf(e.currentTarget, best.id)?.focus();
}

/** The box of a part, when the map shows it. */
export function boxOf(root: HTMLElement, id: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>("[data-part]")].find((box) => box.dataset.part === id);
}

function BandTitle({ band, width, onFold, copy }: { band: DrawnBand; width: number; onFold: () => void; copy: SystemPageCopy }) {
  if (band.y === null) return null;
  return (
    <div className="pointer-events-none absolute left-0 border-t border-[var(--color-border-default)]" style={{ top: band.y, width, paddingTop: TITLE_TOP }}>
      <p data-band-title aria-hidden className="m-0 w-max bg-[var(--color-bg-root)] pr-2 font-mono text-[10px] tracking-[1.2px] text-[var(--color-text-tertiary)]" style={{ marginLeft: band.x, lineHeight: `${TITLE_LINE}px` }}>
        {band.titleLines.map((line, i) => (
          <span key={i} className="block whitespace-pre">
            {line}
          </span>
        ))}
      </p>
      {band.more > 0 && (
        <button type="button" aria-expanded={band.open} onClick={onFold} className={cn(TEXT_LINK, "pointer-events-auto absolute right-0 top-2 bg-[var(--color-bg-root)] pl-2 text-xs")} style={{ lineHeight: `${TITLE_LINE}px` }}>
          {band.open ? copy.showFewer : band.key === OUTSIDE ? copy.showAll(band.more) : copy.showMore(band.more)}
        </button>
      )}
    </div>
  );
}

/** The outside systems while they are folded. With names left out, the button above opens them too, and is the one the keyboard reaches. */
function OutsideNames({ row, y, lit, onOpen }: { row: NonNullable<DrawnBand["row"]>; y: number; lit: ReadonlySet<string> | null; onOpen: (() => void) | null }) {
  return (
    <p
      data-outside
      onClick={
        onOpen
          ? (e) => {
              e.stopPropagation();
              onOpen();
            }
          : undefined
      }
      className={cn("absolute left-0 m-0 w-max whitespace-pre text-xs text-[var(--color-text-secondary)]", onOpen && "cursor-pointer hover:text-[var(--color-text-primary)]")}
      style={{ top: y, lineHeight: `${NAME_LINE}px` }}
    >
      {row.lines.map((line, i) => (
        <span key={i} className="block">
          {line.map(({ id, text }) => (
            <span key={id} data-lit={lit?.has(id) || undefined} className={lit ? (lit.has(id) ? "font-medium text-[var(--color-text-primary)]" : "opacity-50") : undefined}>
              {`${text} `}
            </span>
          ))}
          {i === row.lines.length - 1 && row.more}
        </span>
      ))}
    </p>
  );
}

const ARROW_HEAD = "M0 0L8 4L0 8z";

function Marker({ id, color }: { id: string; color: string }) {
  return (
    <marker id={id} viewBox="0 0 8 8" refX="4" refY="4" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto-start-reverse">
      <path d={ARROW_HEAD} fill={color} />
    </marker>
  );
}

const LABEL = { size: 11, character: 6.8, height: 15 };

/** "396", or "↓ 396 ↑ 1" when links run both ways. A single link needs no count. */
function countLabel(line: Connection, laid: LaidLine): string {
  const { there, back } = connectionCounts(line);
  if (back && there) return laid.forward ? `↓${formatNumber(there)} ↑${formatNumber(back)}` : `↓${formatNumber(back)} ↑${formatNumber(there)}`;
  return there + back > 1 ? formatNumber(there + back) : "";
}

function Lines({ drawing: { layout, lines, bands, dots, crowded }, lit, trace }: { drawing: Drawing; lit: Lit | null; trace: DrawnTrace | null }) {
  const moving = trace !== null;
  const id = useId();
  const paths = useMemo(() => layout.lines.map((l) => ({ ...l, d: pathOf(l.curves), line: lines.get(l.id)! })), [layout, lines]);
  const labels = useMemo(() => {
    const on = moving || !lit ? [] : paths.filter((p) => lit.lines.has(p.id));
    const words = on.length > MAX_LABELS ? [] : on.flatMap((p) => ({ ...p, text: countLabel(p.line, p) })).filter((p) => p.text);
    const titles = bands.flatMap((b) => (b.y === null ? [] : [{ x: b.x, y: b.y, width: Math.max(...b.titleLines.map((t) => t.length)) * 7.4, height: b.titleLines.length * TITLE_LINE + 10 }]));
    const at = placeLabels(
      words.map((w) => ({ id: w.id, curves: w.curves, width: w.text.length * LABEL.character, height: LABEL.height })),
      [...layout.boxes.values(), ...titles],
    );
    return words.flatMap((w) => (at.has(w.id) ? [{ id: w.id, text: w.text, at: at.get(w.id)! }] : []));
  }, [paths, lit, moving, layout, bands]);
  const rest = dots ? 0.22 : paths.length > MANY_LINES ? 0.45 : 0.85;
  // Among names, only what is looked at keeps its lines.
  const alone = dots && (crowded || lit !== null);
  // Lines pass behind the names there: thin, and lighter when there are many.
  const litOpacity = !dots ? 1 : lit && lit.lines.size > MANY_LIT ? 0.4 : 0.75;

  return (
    <svg width={layout.width} height={layout.height} aria-hidden className="pointer-events-none absolute inset-0 overflow-visible">
      <defs>
        <Marker id={`${id}-rest`} color={LINE} />
        <Marker id={`${id}-lit`} color={INK} />
      </defs>
      {paths
        .filter((p) => (!p.line.quiet && !alone) || lit?.lines.has(p.id))
        // Lit lines go over the others.
        .sort((a, b) => Number(lit?.lines.has(a.id) ?? false) - Number(lit?.lines.has(b.id) ?? false))
        .map(({ id: key, d, line, forward, startArrow, endArrow }) => {
          const on = lit?.lines.has(key) ?? false;
          const marker = `url(#${id}-${on ? "lit" : "rest"})`;
          const color = on ? INK : LINE;
          const width = dots ? 1 : strokeOf(line);
          // A path runs down the page; what a change reaches may lie above.
          const [top, bottom] = forward ? [line.from, line.to] : [line.to, line.from];
          const up = trace !== null && trace.reached.get(top)! > trace.reached.get(bottom)!;
          return (
            <g key={key} data-line={line.role} fill="none" stroke={color} opacity={on ? litOpacity : lit ? 0.14 : rest}>
              <path
                d={d}
                strokeWidth={on && !dots ? width + 0.4 : width}
                strokeDasharray={on && moving ? "6 4" : dashOf(line)}
                className={on && moving ? cn("motion-safe:animate-[graph-marching-ants_1s_linear_infinite]", up && "[animation-direction:reverse]") : undefined}
                markerStart={startArrow ? marker : undefined}
                markerEnd={endArrow ? marker : undefined}
              />
              {line.role === "messages" && <path d={d} strokeWidth={5} strokeDasharray="0 12" strokeLinecap="round" />}
            </g>
          );
        })}
      {labels.map(({ id: key, text, at: [x, y] }) => (
        <text key={key} data-count x={x} y={y + 4} textAnchor="middle" fill={INK} stroke="var(--color-bg-root)" strokeWidth={4} paintOrder="stroke" className="font-mono font-semibold" fontSize={LABEL.size}>
          {text}
        </text>
      ))}
    </svg>
  );
}

interface PartProps {
  drawn: DrawnPart;
  at: Placed;
  kind: string;
  pressed: boolean;
  faded: boolean;
  step: number;
  copy: SystemPageCopy;
  onUnder: (id: string | null) => void;
  onSelect: (id: string) => void;
}

/** What a part's button says and does, the same for a box and a dot. */
function buttonProps({ drawn: { part, said }, at, kind, pressed, step, copy, onUnder, onSelect }: PartProps) {
  return {
    type: "button",
    "data-part": part.id,
    "aria-pressed": pressed,
    // The kind is said once, also when the second line starts with it.
    "aria-label": [part.label, said.startsWith(kind) ? null : kind, said, step ? copy.atStep(step) : null].filter(Boolean).join(", "),
    title: [part.label, part.repo && [part.repo, part.path].filter(Boolean).join("/")].filter(Boolean).join(", "),
    onClick: () => onSelect(part.id),
    onPointerEnter: () => onUnder(part.id),
    onPointerLeave: () => onUnder(null),
    onFocus: (e: FocusEvent<HTMLButtonElement>) => e.currentTarget.matches(":focus-visible") && onUnder(part.id),
    onBlur: () => onUnder(null),
    style: { left: at.x, top: at.y, width: at.width, height: at.height },
  } as const;
}

/** A part as a dot and its name, for a map with too many for boxes. */
const PartDot = memo(function PartDot({ radius, ...props }: PartProps & { radius: number }) {
  const { drawn, at, pressed, faded, step } = props;
  return (
    <button
      {...buttonProps(props)}
      className={cn(
        "group absolute block cursor-pointer rounded-md text-left outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-focus-ring)]",
      )}
    >
      <svg width={at.width} height={at.height} aria-hidden className={cn("absolute inset-0 overflow-visible transition-opacity", faded && "opacity-35")}>
        <circle cx={DOT_AT} cy={DOT_DOWN} r={radius} className={pressed ? "fill-[var(--color-accent-secondary)]" : "fill-[var(--color-text-secondary)] group-hover:fill-[var(--color-text-primary)]"} />
      </svg>
      <span className="absolute block w-max whitespace-pre rounded-sm bg-[var(--color-bg-root)] pr-1" style={{ left: DOT_TEXT - 3, top: DOT_DOWN - DOT_LINE / 2, paddingLeft: 3 }}>
        {drawn.name.map((line, i) => (
          <span key={i} data-fit className={cn("block w-max text-[13px] font-medium transition-opacity group-hover:text-[var(--color-text-primary)]", pressed ? "text-[var(--color-text-primary)]" : "text-[var(--color-text-secondary)]", faded && "opacity-35")} style={{ lineHeight: `${DOT_LINE}px` }}>
            {line}
            {step > 0 && i === drawn.name.length - 1 && (
              <span aria-hidden className="ml-1.5 inline-grid h-4 min-w-4 place-items-center rounded-full bg-[var(--color-text-primary)] px-1 text-[10px] font-semibold leading-none text-[var(--color-text-inverse)]">
                {step}
              </span>
            )}
          </span>
        ))}
      </span>
    </button>
  );
});

const PartBox = memo(function PartBox(props: PartProps) {
  const { drawn: { kind: look, name, detail }, at, pressed, faded, step } = props;
  const { outline, back, detail: over, inset } = PART_SHAPES[look.shape];
  const { width, height } = at;
  const Icon = look.icon;
  const solid = look.place === "data" || look.place === "outside";
  return (
    <button
      {...buttonProps(props)}
      className={cn(
        "group absolute block cursor-pointer rounded-lg text-left outline-none transition-opacity focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[9px] focus-visible:outline-[var(--color-focus-ring)]",
        faded && "opacity-60",
      )}
    >
      {pressed && <span aria-hidden className="absolute -inset-[5px] rounded-xl border-2 border-[var(--color-accent-secondary)]" />}
      <svg width={width} height={height} aria-hidden className="absolute inset-0 overflow-visible">
        <g strokeWidth={1.2} className={cn("fill-[var(--color-bg-wash)] group-hover:fill-[var(--color-bg-wash-hover)]", solid ? "stroke-[var(--color-border-hover)]" : "stroke-transparent group-hover:stroke-[var(--color-border-hover)]")}>
          {back && <path d={back(width, height)} />}
          <path data-outline d={outline(width, height)} />
        </g>
        {over && <path data-over d={over(width, height)} fill="none" strokeWidth={1.2} strokeLinecap="round" className="stroke-[var(--color-border-hover)]" />}
      </svg>
      <span className="absolute flex items-center" style={{ left: inset.left, top: inset.top, bottom: inset.bottom, gap: ICON_GAP }}>
        <Icon {...NODE_ICON} size={ICON} aria-hidden className={cn("shrink-0", pressed ? "text-[var(--color-text-primary)]" : "text-[var(--color-text-secondary)]")} />
        <span className="block whitespace-pre">
          {name.map((line, i) => (
            <span key={i} data-fit className="block w-max text-[15px] font-semibold text-[var(--color-text-primary)]" style={{ lineHeight: `${NAME_LINE}px` }}>
              {line}
            </span>
          ))}
          {detail.map((line, i) => (
            <span key={i} data-fit className="block w-max text-xs text-[var(--color-text-secondary)]" style={{ lineHeight: `${DETAIL_LINE}px` }}>
              {line}
            </span>
          ))}
        </span>
      </span>
      {step > 0 && (
        <span aria-hidden className="absolute -right-2.5 -top-2.5 grid h-5 min-w-5 place-items-center rounded-full bg-[var(--color-text-primary)] px-1 text-xs font-semibold leading-none text-[var(--color-text-inverse)]">
          {step}
        </span>
      )}
    </button>
  );
});
