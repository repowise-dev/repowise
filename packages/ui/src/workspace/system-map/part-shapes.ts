/**
 * The outline of each kind of part, and the area inside it that text may use.
 * Outlines are drawn for the size a box was given, so a taller box keeps its
 * curves and corners. Pure, no React.
 */

export type ShapeName = "box" | "window" | "hexagon" | "stack" | "sheet" | "drum" | "pipe" | "pill";

/** Room kept free at each side of the text and icon. */
export interface Inset {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

export interface PartShape {
  inset: Inset;
  /** The filled outline. */
  outline: (w: number, h: number) => string;
  /** What shows of a second outline behind the first: fills are see-through. */
  back?: (w: number, h: number) => string;
  /** Lines over the fill. */
  detail?: (w: number, h: number) => string;
}

const rect = (x: number, y: number, w: number, h: number, r: number) =>
  `M${x + r} ${y}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}v${h - 2 * r}a${r} ${r} 0 0 1 ${-r} ${r}h${2 * r - w}a${r} ${r} 0 0 1 ${-r} ${-r}v${2 * r - h}a${r} ${r} 0 0 1 ${r} ${-r}z`;

const RADIUS = 7;
/** How far the second sheet of a stack shows. */
const STACK = 5;
/** Height of a window's title bar. */
const BAR = 12;
const FOLD = 14;
/** Half the height of a drum's lid, and half the width of a pipe's end. */
const CURVE = 9;
const POINT = 12;

export const PART_SHAPES: Readonly<Record<ShapeName, PartShape>> = {
  box: { inset: { left: 12, right: 14, top: 9, bottom: 9 }, outline: (w, h) => rect(0, 0, w, h, RADIUS) },
  window: {
    inset: { left: 12, right: 14, top: BAR + 7, bottom: 8 },
    outline: (w, h) => rect(0, 0, w, h, RADIUS),
    detail: (w) => `M0 ${BAR}H${w}M8 ${BAR / 2}h.1M14 ${BAR / 2}h.1M20 ${BAR / 2}h.1`,
  },
  hexagon: {
    inset: { left: POINT + 6, right: POINT + 6, top: 9, bottom: 9 },
    outline: (w, h) => `M${POINT} 0H${w - POINT}L${w} ${h / 2}L${w - POINT} ${h}H${POINT}L0 ${h / 2}z`,
  },
  stack: {
    inset: { left: 12, right: 14 + STACK, top: 9 + STACK, bottom: 9 },
    outline: (w, h) => rect(0, STACK, w - STACK, h - STACK, RADIUS),
    back: (w, h) =>
      `M${STACK} ${STACK}A${RADIUS} ${RADIUS} 0 0 1 ${STACK + RADIUS} 0H${w - RADIUS}a${RADIUS} ${RADIUS} 0 0 1 ${RADIUS} ${RADIUS}V${h - STACK - RADIUS}a${RADIUS} ${RADIUS} 0 0 1 ${-STACK} ${RADIUS - 1}V${STACK + RADIUS}a${RADIUS} ${RADIUS} 0 0 0 ${-RADIUS} ${-RADIUS}z`,
    detail: (w, h) => `M${RADIUS} ${STACK}H${w - STACK - RADIUS}a${RADIUS} ${RADIUS} 0 0 1 ${RADIUS} ${RADIUS}V${h - RADIUS}`,
  },
  sheet: {
    inset: { left: 12, right: FOLD + 5, top: 9, bottom: 9 },
    outline: (w, h) => `M0 0H${w - FOLD}L${w} ${FOLD}V${h}H0z`,
    detail: (w) => `M${w - FOLD} 0V${FOLD}H${w}`,
  },
  drum: {
    inset: { left: 12, right: 14, top: 2 * CURVE + 4, bottom: CURVE + 4 },
    outline: (w, h) => `M0 ${CURVE}A${w / 2} ${CURVE} 0 0 1 ${w} ${CURVE}V${h - CURVE}A${w / 2} ${CURVE} 0 0 1 0 ${h - CURVE}z`,
    detail: (w) => `M0 ${CURVE}A${w / 2} ${CURVE} 0 0 0 ${w} ${CURVE}`,
  },
  pipe: {
    inset: { left: CURVE + 6, right: 2 * CURVE + 7, top: 9, bottom: 9 },
    outline: (w, h) => `M${CURVE} 0H${w - CURVE}A${CURVE} ${h / 2} 0 0 1 ${w - CURVE} ${h}H${CURVE}A${CURVE} ${h / 2} 0 0 1 ${CURVE} 0z`,
    detail: (w, h) => `M${w - CURVE} 0A${CURVE} ${h / 2} 0 0 0 ${w - CURVE} ${h}`,
  },
  pill: { inset: { left: 18, right: 20, top: 9, bottom: 9 }, outline: (w, h) => rect(0, 0, w, h, Math.min(h / 2, 27)) },
};
