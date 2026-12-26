/**
 * Text that fits a width: measured with the page's own font, broken where a
 * name breaks (after - / _ . or a space), and shortened only when it is still
 * too long for the lines it may take. Pure but for the canvas it measures on.
 */

export interface TextStyle {
  size: number;
  weight: number;
  mono?: boolean;
  /** Extra room after each character. */
  tracking?: number;
}

export type Measure = (text: string, style: TextStyle) => number;

/** Wide scripts take a full em; the rest is a little over what the product's fonts take. */
const WIDE = /[\u1100-\u11ff\u2e80-\ua4cf\uac00-\ud7af\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]/;

/** For where nothing can be measured (a server, a test). */
export const estimateText: Measure = (text, { size, mono, tracking = 0 }) =>
  [...text].reduce((sum, c) => sum + (WIDE.test(c) ? 1 : mono ? 0.62 : 0.6) * size + tracking, 0);

/** Measures as the browser draws, in the given font families. */
export function textMeasurer(sans: string, mono: string): Measure {
  const context = typeof OffscreenCanvas === "undefined" ? null : new OffscreenCanvas(1, 1).getContext("2d");
  if (!context) return estimateText;
  const known = new Map<string, number>();
  return (text, style) => {
    const font = `${style.weight} ${style.size}px ${style.mono ? mono : sans}`;
    const key = `${font}\u0000${text}`;
    let width = known.get(key);
    if (width === undefined) {
      context.font = font;
      width = context.measureText(text).width;
      known.set(key, width);
    }
    return width + [...text].length * (style.tracking ?? 0);
  };
}

export interface Fitted {
  lines: string[];
  /** The text was too long and ends in "…". */
  cut: boolean;
}

/** Pieces a line may break after: "repo-", "docs/", "a ", and each wide character. */
function pieces(text: string): string[] {
  return text.match(/[\u2e80-\ua4cf\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]|[^\s\-/_.\u2e80-\ua4cf\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]*[\s\-/_.]+|[^\s\-/_.\u2e80-\ua4cf\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]+/g) ?? [];
}

export function fitText(text: string, width: number, maxLines: number, measure: (text: string) => number): Fitted {
  const fits = (line: string) => measure(line.trimEnd()) <= width;
  if (fits(text)) return { lines: [text], cut: false };
  const lines: string[] = [];
  let line = "";
  const add = (piece: string) => {
    if (!line || fits(line + piece)) line += piece;
    else {
      lines.push(line);
      line = piece;
    }
  };
  // A piece wider than the line itself breaks between characters.
  for (const piece of pieces(text)) {
    if (fits(piece)) add(piece);
    else for (const c of piece) add(c);
  }
  lines.push(line);
  if (lines.length <= maxLines) return { lines: lines.map((l) => l.trimEnd()), cut: false };
  let last = [...lines.slice(maxLines - 1).join("")];
  while (last.length > 1 && !fits(`${last.join("")}…`)) last = last.slice(0, -1);
  return { lines: [...lines.slice(0, maxLines - 1).map((l) => l.trimEnd()), `${last.join("").trimEnd()}…`], cut: true };
}
