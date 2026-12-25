"use client";

import { cn } from "../lib/cn";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Copy, Download, Maximize2, X, ZoomIn, ZoomOut, RotateCcw } from "lucide-react";
import { resolveToken, useThemeVersion } from "../shared/use-theme-tokens";
import { toFriendlyMessage } from "../lib/errors";
import { Skeleton } from "../ui/skeleton";
import { estimateDiagramSize, orientForColumn, type DiagramSize } from "./mermaid-size";

type MermaidSecurityLevel = "strict" | "loose";

interface MermaidDiagramProps {
  chart: string;
  /**
   * Mermaid's HTML/script sandbox level. Defaults to "strict" (the safe
   * choice) so untrusted, LLM-authored content — e.g. rendered inline in
   * chat — can't inject markup. The wiki renderer opts into "loose" for
   * richer HTML labels in trusted, pipeline-generated diagrams.
   */
  securityLevel?: MermaidSecurityLevel;
  /** Sit on the page between two hairlines instead of in a card. */
  flush?: boolean;
}

/**
 * Mermaid's palette, from the live design tokens. `theme: "base"` is the only
 * built-in theme that honors a full custom palette.
 *
 * The look is neutral: soft raised nodes with a hairline border on the frame's
 * surface, solid hairline connectors, quiet cluster frames, and no fill accent.
 * Orange marks interaction only (a linked node's border on hover), as the
 * design language reserves it for links and focus.
 *
 * `themeVariables` must be concrete colors because mermaid derives shades from
 * them, so they are read off <html> and rebuilt on each theme switch.
 * `themeCSS` paints with `var()` instead: the SVG is inline, so each diagram
 * takes the tokens of the scope it sits in, including a band that pins the
 * other theme.
 */
function mermaidThemeConfig() {
  // Rendered only client-side (dynamic import inside an effect), so the live
  // computed tokens always resolve — no SSR fallback needed.
  const surface = resolveToken("--color-bg-surface");
  const elevated = resolveToken("--color-bg-elevated");
  const text = resolveToken("--color-text-primary");
  const textSecondary = resolveToken("--color-text-secondary");
  const line = resolveToken("--color-text-tertiary");
  const hairline = resolveToken("--color-border-hover");
  const fontSans = resolveToken("--font-sans") || "ui-sans-serif, system-ui, sans-serif";

  return {
    theme: "base" as const,
    themeVariables: {
      background: surface,
      fontFamily: fontSans,
      fontSize: "15px",
      primaryColor: elevated,
      primaryBorderColor: hairline,
      primaryTextColor: text,
      secondaryColor: elevated,
      tertiaryColor: surface,
      lineColor: line,
      textColor: textSecondary,
      nodeBorder: hairline,
      clusterBkg: "transparent",
      clusterBorder: hairline,
      edgeLabelBackground: surface,
    },
    // Flowchart polish themeVariables can't express. Every node is painted
    // alike, and fill and label ink always change together. No positional
    // selectors: a linked node sits alone in its <a>, so :first-of-type
    // matches every one of them.
    themeCSS: `
      /* .label-container is the shape body: a rect or polygon, or a group of
         paths for drawn shapes like the stadium. Broader selectors also hit
         label backgrounds and the parts of state and ER shapes. */
      .node .label-container, .node .label-container path {
        fill: var(--color-bg-elevated);
        stroke: var(--color-border-hover);
        stroke-width: 1px;
      }
      .node rect.label-container { rx: 8px; ry: 8px; }
      .nodeLabel, .nodeLabel * { color: var(--color-text-primary); fill: var(--color-text-primary); }
      .nodeLabel b { font-weight: 600; }
      .nodeLabel small { font-size: 12px; color: var(--color-text-secondary); }
      .node.clickable { cursor: pointer; }
      .node.clickable:hover .label-container, .node.clickable:hover .label-container path {
        stroke: var(--color-accent-primary);
      }
      .edgePaths path, .flowchart-link { stroke: var(--color-text-tertiary); }
      .edge-thickness-normal { stroke-width: 1px; }
      .edge-thickness-thick { stroke-width: 2px; }
      marker path, .marker, .arrowheadPath {
        fill: var(--color-text-tertiary);
        stroke: var(--color-text-tertiary);
      }
      /* Mermaid leaves edge label text uncolored; without this a labelled
         edge renders as a blank box. */
      .edgeLabel, .edgeLabel p, .edgeLabel span {
        color: var(--color-text-secondary);
        fill: var(--color-text-secondary);
        background-color: var(--color-bg-surface);
        font-family: var(--font-mono);
        font-size: 12px;
      }
      .edgeLabel rect, .labelBkg { fill: var(--color-bg-surface); background-color: var(--color-bg-surface); }
      .cluster rect {
        fill: transparent;
        stroke: var(--color-border-hover);
        stroke-width: 1px;
        rx: 12px; ry: 12px;
      }
      .cluster-label, .cluster-label *, .cluster text {
        color: var(--color-text-secondary);
        fill: var(--color-text-secondary);
        font-family: var(--font-mono);
        font-size: 12px;
      }
    `,
  };
}

let mermaidSignature = "";

/** Sizes already drawn this session, so a diagram met again reserves exactly. */
const drawnSizes = new Map<string, DiagramSize>();
const MAX_DRAWN = 200;

async function ensureMermaid(securityLevel: MermaidSecurityLevel) {
  const { default: mermaid } = await import("mermaid");
  const config = mermaidThemeConfig();
  // mermaid.initialize is global/singleton, so the security level is folded
  // into the signature: a strict→loose (or palette) change reconfigures it.
  const signature = JSON.stringify([config.themeVariables, config.themeCSS, securityLevel]);
  // Re-initialize when the resolved palette changes (i.e. on theme switch);
  // mermaid.initialize is global, so a new signature reconfigures it in place.
  if (signature !== mermaidSignature) {
    mermaid.initialize({
      startOnLoad: false,
      theme: config.theme,
      themeVariables: config.themeVariables,
      themeCSS: config.themeCSS,
      // useMaxWidth would scale wide diagrams down to the prose column,
      // shrinking node text to unreadable sizes. Render at natural size
      // instead — the inline wrapper scrolls and the dialog pans/zooms.
      flowchart: {
        htmlLabels: true,
        // Smooth curves read as one fan where several arrows leave a box;
        // the extra spacing keeps their labels from touching.
        curve: "basis",
        padding: 16,
        nodeSpacing: 60,
        rankSpacing: 72,
        useMaxWidth: false,
      },
      sequence: { useMaxWidth: false },
      state: { useMaxWidth: false },
      class: { useMaxWidth: false },
      er: { useMaxWidth: false },
      securityLevel,
    });
    mermaidSignature = signature;
  }
  return mermaid;
}

function useMermaidRender(
  chart: string,
  target: HTMLDivElement | null,
  securityLevel: MermaidSecurityLevel,
) {
  const [error, setError] = useState<string | null>(null);
  // Bumped after every successful render so consumers (fit-to-viewport in the
  // dialog) can react once the SVG actually exists.
  const [renderTick, setRenderTick] = useState(0);
  const themeVersion = useThemeVersion();

  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    setError(null);
    ensureMermaid(securityLevel).then((mermaid) => {
      const id = `mermaid-${Math.random().toString(36).slice(2)}`;
      mermaid
        .render(id, chart)
        .then(({ svg }) => {
          if (cancelled || !target) return;
          target.innerHTML = svg;
          const svgEl = target.querySelector("svg");
          if (svgEl) {
            // Keep the natural width/height mermaid computed (useMaxWidth:
            // false). Stripping them collapses the SVG to zero width inside
            // content-sized containers — the old "blank maximize dialog" bug.
            svgEl.style.display = "block";
          }
          const size = svgNaturalSize(target);
          if (size) {
            // Bounded: the oldest entry goes first once a long session has
            // drawn a few hundred distinct diagrams.
            if (!drawnSizes.has(chart) && drawnSizes.size >= MAX_DRAWN) drawnSizes.delete(drawnSizes.keys().next().value!);
            drawnSizes.set(chart, size);
          }
          setRenderTick((t) => t + 1);
        })
        .catch((e: unknown) => {
          if (!cancelled) setError(toFriendlyMessage(e, "Diagram render failed"));
        });
    });
    return () => {
      cancelled = true;
    };
  }, [chart, target, themeVersion, securityLevel]);

  return { error, renderTick };
}

/** Natural SVG size as rendered by mermaid (transform-independent). */
function svgNaturalSize(container: HTMLDivElement | null): { w: number; h: number } | null {
  const svg = container?.querySelector("svg");
  if (!svg) return null;
  const w = parseFloat(svg.getAttribute("width") ?? "");
  const h = parseFloat(svg.getAttribute("height") ?? "");
  if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) return { w, h };
  const vb = svg.viewBox?.baseVal;
  if (vb && vb.width > 0 && vb.height > 0) return { w: vb.width, h: vb.height };
  return null;
}

/** Scale that fits `size` inside a box. Never above 1: magnifying a small
 *  diagram to fill the column blurs it and says nothing extra. */
function fitScale(size: { w: number; h: number } | null, boxW: number, boxH: number): number {
  if (!size) return 1;
  const s = Math.min(1, boxW / size.w, boxH / size.h);
  return s > 0 && Number.isFinite(s) ? s : 1;
}

const CSS_VAR = /var\(\s*(--[\w-]+)\s*(?:,([^()]*))?\)/g;

/**
 * The rendered diagram as a file that stands on its own: every `var(--token)`
 * resolved to the color it has where the diagram sits, and the frame's surface
 * painted behind it, so it reads the same outside the page in either theme.
 */
function standaloneSvg(container: HTMLDivElement | null): string | null {
  const svg = container?.querySelector("svg");
  if (!container || !svg) return null;
  const scope = getComputedStyle(container);
  const clone = svg.cloneNode(true) as SVGSVGElement;
  const vb = svg.viewBox?.baseVal;
  const size = svgNaturalSize(container);
  const ground = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  ground.setAttribute("x", String(vb?.width ? vb.x : 0));
  ground.setAttribute("y", String(vb?.height ? vb.y : 0));
  ground.setAttribute("width", String(vb?.width || size?.w || 0));
  ground.setAttribute("height", String(vb?.height || size?.h || 0));
  ground.setAttribute("fill", "var(--color-bg-surface)");
  clone.insertBefore(ground, clone.firstChild);
  let text = new XMLSerializer().serializeToString(clone);
  if (!/^<svg[^>]*\sxmlns=/.test(text)) {
    text = text.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
  }
  const resolve = (css: string) =>
    css.replace(
      CSS_VAR,
      (_, name: string, fallback?: string) =>
        scope.getPropertyValue(name).trim() || resolveToken(name) || fallback?.trim() || "currentColor",
    );
  // Only style sheets and attribute values carry tokens; a label that reads
  // "var(--x)" is text and stays as written.
  return text
    .replace(/(<style[^>]*>)([\s\S]*?)(<\/style>)/g, (_, open: string, css: string, close: string) => open + resolve(css) + close)
    .replace(/="([^"]*var\([^"]*)"/g, (_, value: string) => `="${resolve(value)}"`);
}

function downloadSvg(container: HTMLDivElement | null): void {
  const svg = standaloneSvg(container);
  if (!svg) return;
  const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "diagram.svg";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

const ICON_BUTTON =
  "p-1.5 rounded text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent-primary)] disabled:opacity-40";

/** Copy the Mermaid source and download the drawn SVG, with native browser APIs. */
function DiagramActions({ chart, container }: { chart: string; container: HTMLDivElement | null }) {
  const [copy, setCopy] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);
  const show = (state: "copied" | "failed") => {
    setCopy(state);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopy("idle"), 2000);
  };
  const copySource = async () => {
    try {
      await navigator.clipboard.writeText(chart);
      show("copied");
    } catch {
      // No clipboard (plain HTTP) or permission refused.
      show("failed");
    }
  };
  const copied = copy === "copied";
  const label = copied ? "Mermaid source copied" : copy === "failed" ? "Copy failed" : "";
  return (
    <>
      <button
        type="button"
        onClick={copySource}
        className={ICON_BUTTON}
        aria-label={label || "Copy Mermaid source"}
        title={copied ? "Copied" : copy === "failed" ? "Copy failed" : "Copy Mermaid"}
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      </button>
      <button
        type="button"
        onClick={() => downloadSvg(container)}
        disabled={!container?.querySelector("svg")}
        className={ICON_BUTTON}
        aria-label="Download diagram as SVG"
        title="Download SVG"
      >
        <Download className="h-3.5 w-3.5" />
      </button>
      <span aria-live="polite" className="sr-only">
        {label}
      </span>
    </>
  );
}

function MaximizedDialog({
  chart,
  securityLevel,
  onClose,
}: {
  chart: string;
  securityLevel: MermaidSecurityLevel;
  onClose: () => void;
}) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ startX: number; startY: number; panX: number; panY: number } | null>(null);
  const { error, renderTick } = useMermaidRender(chart, container, securityLevel);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  // Lock page scroll while the dialog is open so nothing behind it moves.
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, []);

  // Pinch/scroll zooms the *diagram*, never the page. Must be a non-passive
  // native listener — React's onWheel can't preventDefault, which is how
  // trackpad pinches used to fall through and zoom the whole browser view.
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = Math.exp(-e.deltaY * 0.002);
      setZoom((z) => Math.min(4, Math.max(0.1, z * factor)));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  // Fit-to-viewport once the SVG exists (and again after theme re-renders).
  useEffect(() => {
    if (renderTick === 0) return;
    const size = svgNaturalSize(container);
    const vp = viewportRef.current;
    if (!size || !vp) return;
    setZoom(fitScale(size, vp.clientWidth - 64, vp.clientHeight - 64));
    setPan({ x: 0, y: 0 });
  }, [renderTick, container]);

  const onMouseDown = (e: React.MouseEvent) => {
    dragRef.current = { startX: e.clientX, startY: e.clientY, panX: pan.x, panY: pan.y };
  };
  const onMouseMove = (e: React.MouseEvent) => {
    if (!dragRef.current) return;
    setPan({
      x: dragRef.current.panX + (e.clientX - dragRef.current.startX),
      y: dragRef.current.panY + (e.clientY - dragRef.current.startY),
    });
  };
  const onMouseUp = () => {
    dragRef.current = null;
  };

  const reset = () => {
    const vp = viewportRef.current;
    setZoom(vp ? fitScale(svgNaturalSize(container), vp.clientWidth - 64, vp.clientHeight - 64) : 1);
    setPan({ x: 0, y: 0 });
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Maximized diagram"
      className="fixed inset-0 z-50 flex flex-col bg-[var(--color-bg-inset)]/95 backdrop-blur-sm"
    >
      <div className="flex items-center justify-between gap-2 border-b border-[var(--color-border-default)] bg-[var(--color-bg-surface)] px-4 py-2">
        <span className="text-xs font-medium uppercase tracking-wider text-[var(--color-text-tertiary)]">
          Diagram
        </span>
        <div className="flex items-center gap-1">
          <DiagramActions chart={chart} container={container} />
          <span aria-hidden className="mx-1 h-4 w-px bg-[var(--color-border-default)]" />
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.1, z - 0.25))}
            className="p-1.5 rounded hover:bg-[var(--color-bg-elevated)] text-[var(--color-text-secondary)]"
            aria-label="Zoom out"
          >
            <ZoomOut className="h-4 w-4" />
          </button>
          <span className="text-xs font-mono tabular-nums text-[var(--color-text-tertiary)] w-12 text-center">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(4, z + 0.25))}
            className="p-1.5 rounded hover:bg-[var(--color-bg-elevated)] text-[var(--color-text-secondary)]"
            aria-label="Zoom in"
          >
            <ZoomIn className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={reset}
            className="p-1.5 rounded hover:bg-[var(--color-bg-elevated)] text-[var(--color-text-secondary)]"
            aria-label="Reset zoom"
          >
            <RotateCcw className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="ml-2 p-1.5 rounded hover:bg-[var(--color-bg-elevated)] text-[var(--color-text-secondary)]"
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>
      <div
        ref={viewportRef}
        className="flex-1 overflow-hidden cursor-grab active:cursor-grabbing bg-[var(--color-bg-surface)]"
        onMouseDown={onMouseDown}
        onMouseMove={onMouseMove}
        onMouseUp={onMouseUp}
        onMouseLeave={onMouseUp}
      >
        {error ? (
          <p className="p-6 text-sm text-[var(--color-error)]">Mermaid error: {error}</p>
        ) : (
          <div
            className="w-full h-full flex items-center justify-center"
            style={{
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
              transformOrigin: "center center",
              transition: dragRef.current ? "none" : "transform 0.12s ease-out",
            }}
          >
            <div ref={setContainer} className="w-max" />
          </div>
        )}
      </div>
    </div>
  );
}

/** `p-4` on the frame, both sides — the width a diagram cannot use. */
const FRAME_PADDING = 32;

/** Below this the 15px node labels come out under 10px. */
const READABLE_SCALE = 0.65;

export function MermaidDiagram({ chart: source, securityLevel = "strict", flush = false }: MermaidDiagramProps) {
  const chart = useMemo(() => orientForColumn(source), [source]);
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [maximized, setMaximized] = useState(false);
  const frameRef = useRef<HTMLDivElement | null>(null);
  // `height` is null for an SVG that states no size: it shows unscaled.
  const [fit, setFit] = useState<{ scale: number; height: number | null } | null>(null);
  const { error, renderTick } = useMermaidRender(chart, container, securityLevel);
  const reserve = useMemo(() => drawnSizes.get(chart) ?? estimateDiagramSize(chart), [chart]);
  // A new chart holds its own space until it is drawn, not the last one's fit.
  useEffect(() => setFit(null), [chart]);

  // Fit the rendered SVG to the column it is read in. Width only: a wide
  // diagram clipped mid-subgraph is the failure this exists to stop, whereas a
  // tall one still reads by scrolling the way the prose around it does.
  //
  // Reserving the *scaled* height is the other half — a transform does not
  // change layout, so without it the frame keeps the natural height and a
  // scaled-down diagram sits in a pool of empty space.
  useEffect(() => {
    const frame = frameRef.current;
    if (!frame || renderTick === 0) return;
    const refit = () => {
      const size = svgNaturalSize(container);
      const scale = fitScale(size, frame.clientWidth - FRAME_PADDING, Infinity);
      setFit({ scale, height: size ? size.h * scale : null });
    };
    refit();
    // Re-fit when the column resizes — the sidebar collapsing is a resize, and
    // a diagram fitted to the narrow column would otherwise stay small in the
    // wide one.
    const observer = new ResizeObserver(refit);
    observer.observe(frame);
    return () => observer.disconnect();
  }, [renderTick, container]);

  if (error) {
    return (
      <div className="rounded border border-[var(--color-border-default)] p-3 text-xs text-[var(--color-error)]">
        Mermaid error: {error}
      </div>
    );
  }

  return (
    <>
      <figure
        ref={frameRef}
        className={cn(
          "group relative border-[var(--color-border-default)]",
          flush
            ? // The label grounds inside the drawing read `surface`; here the page is the ground.
              "mt-9 mb-6 border-y [--color-bg-surface:var(--color-bg-root)]"
            : "my-4 rounded-lg border bg-[var(--color-bg-surface)]",
        )}
      >
        {/* Hidden until the diagram is hovered or a button is focused, and
            always shown where there is no hover (touch). */}
        <div
          className={cn(
            "absolute z-10 flex items-center gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity",
            flush
              ? // In the space above the rule, so it never covers a box of the drawing.
                "right-0 bottom-full"
              : "top-2 right-2 rounded-md border border-[var(--color-border-default)] bg-[var(--color-bg-surface)]/80 p-0.5 backdrop-blur",
            // Too small to read in the column: the way to full size stays in sight.
            fit && fit.scale < READABLE_SCALE && "opacity-100",
          )}
        >
          <DiagramActions chart={chart} container={container} />
          <button
            type="button"
            onClick={() => setMaximized(true)}
            className={ICON_BUTTON}
            aria-label="Maximize diagram"
            title="Maximize"
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </button>
        </div>
        {/* Scaled to the column and centred, so the whole diagram is on screen
            at once. Dense ones do come out small; the maximize button above is
            the way into those, and it pans and zooms. */}
        {/* The image role sits on the drawing, not the figure, so the buttons
            above stay reachable to assistive technology. */}
        <div
          role="img"
          aria-label="Mermaid diagram"
          className="flex justify-center overflow-y-auto overflow-x-hidden p-4"
          style={{ maxHeight: "75vh", ...(fit?.height != null ? { height: fit.height + FRAME_PADDING } : {}) }}
        >
          {/* Until the drawing is fitted, a silhouette of about its fitted
              size holds the space, so the page does not grow under the reader
              when mermaid lands. Width-capped like the fit, so its aspect
              ratio gives the scaled height in any column, server-rendered
              included. The drawing waits out of flow, clipped to nothing. */}
          {!fit && (
            <Skeleton
              aria-hidden
              className="shrink-0"
              style={{ width: reserve.w, maxWidth: "100%", aspectRatio: `${reserve.w} / ${reserve.h}` }}
            />
          )}
          <div
            ref={setContainer}
            className={fit ? "w-max shrink-0" : "invisible absolute h-0 w-0 overflow-hidden"}
            style={fit ? { transform: `scale(${fit.scale})`, transformOrigin: "top center" } : {}}
          />
        </div>
      </figure>

      {maximized && (
        <MaximizedDialog
          chart={chart}
          securityLevel={securityLevel}
          onClose={() => setMaximized(false)}
        />
      )}
    </>
  );
}
