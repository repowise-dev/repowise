"use client";

/**
 * The map's window: its size, the zoom, dragging, and keeping the chosen box
 * in sight. Panning is the browser's own scrolling, so touch, wheel and
 * keyboard focus work without code here.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type PointerEvent } from "react";
import type { MapLayout } from "./system-layout";

/** The smallest text is 12px; below that it is hard to read, so the map scrolls instead. */
const FIT_MIN = 1;
const FIT_MAX = 1.1;
const ZOOM_MIN = 0.5;
const ZOOM_MAX = 2;
const ZOOM_STEP = 1.2;
/** Free room around the drawing. */
export const STAGE_PAD = 16;
/** A press that moves less is a click. */
const DRAG_FROM = 4;

function useSize(element: HTMLElement | null) {
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    if (!element) return;
    const measure = () => setSize({ width: element.offsetWidth, height: element.offsetHeight });
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);
  return size;
}

export interface MapStage {
  ref: (element: HTMLDivElement | null) => void;
  zoom: number;
  zoomIn: () => void;
  zoomOut: () => void;
  fit: () => void;
  onPointerDown: (e: PointerEvent<HTMLDivElement>) => void;
  onPointerMove: (e: PointerEvent<HTMLDivElement>) => void;
  /** True once after a drag, so the click that ends it chooses nothing. */
  dragged: () => boolean;
}

export function useMapStage(layout: MapLayout, selected: string | null): MapStage {
  const [element, ref] = useState<HTMLDivElement | null>(null);
  const { width, height } = useSize(element);
  const [chosen, setChosen] = useState<number | null>(null);
  const fits = Math.min((width - 2 * STAGE_PAD) / layout.width, (height - 2 * STAGE_PAD) / layout.height);
  const zoom = chosen ?? (width ? Math.min(FIT_MAX, Math.max(FIT_MIN, fits)) : 1);
  const change = useCallback((by: number) => setChosen(Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom * by))), [zoom]);

  // Zooming keeps the middle of the window where it is.
  const before = useRef(zoom);
  useLayoutEffect(() => {
    const by = zoom / before.current;
    before.current = zoom;
    if (!element || by === 1) return;
    element.scrollLeft = (element.scrollLeft + element.clientWidth / 2) * by - element.clientWidth / 2;
    element.scrollTop = (element.scrollTop + element.clientHeight / 2) * by - element.clientHeight / 2;
  }, [element, zoom]);

  // Not a React handler: those are passive, and the page would zoom too.
  useEffect(() => {
    if (!element) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      change(e.deltaY < 0 ? 1.1 : 1 / 1.1);
    };
    element.addEventListener("wheel", onWheel, { passive: false });
    return () => element.removeEventListener("wheel", onWheel);
  }, [element, change]);

  const at = selected ? layout.boxes.get(selected) : undefined;
  useEffect(() => {
    if (!element || !at) return;
    const inView = (from: number, size: number, start: number, room: number) => from - STAGE_PAD >= start && from + size + 2 * STAGE_PAD <= start + room;
    const [x, y] = [at.x * zoom, at.y * zoom];
    if (!inView(x, at.width * zoom, element.scrollLeft, element.clientWidth)) element.scrollLeft = x + (at.width * zoom - element.clientWidth) / 2;
    if (!inView(y, at.height * zoom, element.scrollTop, element.clientHeight)) element.scrollTop = y + (at.height * zoom - element.clientHeight) / 2;
    // The window narrows when the panel opens, so its size counts too.
  }, [element, at, zoom, width, height]);

  const press = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null);
  return {
    ref,
    zoom,
    zoomIn: () => change(ZOOM_STEP),
    zoomOut: () => change(1 / ZOOM_STEP),
    fit: () => setChosen(null),
    onPointerDown: (e) => {
      if (!element || e.button !== 0) return;
      press.current = { x: e.clientX, y: e.clientY, left: element.scrollLeft, top: element.scrollTop, moved: false };
    },
    onPointerMove: (e) => {
      const from = press.current;
      // Touch already scrolls.
      if (!element || !from || !e.buttons || e.pointerType === "touch") return;
      const [dx, dy] = [e.clientX - from.x, e.clientY - from.y];
      if (Math.hypot(dx, dy) > DRAG_FROM) from.moved = true;
      if (!from.moved) return;
      element.scrollLeft = from.left - dx;
      element.scrollTop = from.top - dy;
    },
    dragged: () => {
      const moved = press.current?.moved ?? false;
      press.current = null;
      return moved;
    },
  };
}
