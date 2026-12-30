import type { ReactNode } from "react";
import { cn } from "@repowise-dev/ui/lib/cn";
import { INLINE_LINK } from "@repowise-dev/ui/shared/link-styles";
import { MOMENT_ART } from "./moment-art";

/**
 * The shared look of the dialogs that present instead of asking: What's new and
 * the welcome. A strip of pixel art over the heading, then sections parted by
 * hairlines: no cards and no colour keys.
 *
 * One scale for both: 22px title, 16px section heading, 15px body, 12px caption;
 * 16px gutters on a phone and 32px on a desktop; a 12px shell radius and 8px
 * inside it.
 */

/** The dialog ground, plus a 44px close target in the top corner. Pass to
 *  `DialogContent` with the dialog's own sizing. */
export const MOMENT_GROUND =
  "gap-0 bg-[var(--color-release-ground)] p-0 " +
  "[&>button:last-child]:right-2 [&>button:last-child]:top-2 [&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:rounded-lg [&>button:last-child]:bg-[color-mix(in_srgb,var(--color-release-ground)_80%,transparent)] [&>button:last-child]:ring-offset-0";

/** Below 561px a full-height sheet; above, a centred dialog. Add the desktop
 *  width (`min-[561px]:max-w-*`) and height at the call site. */
export const MOMENT_SHEET =
  "left-0 top-0 flex h-dvh max-h-none w-full max-w-none translate-x-0 translate-y-0 flex-col overflow-hidden rounded-none border-0 " +
  "min-[561px]:left-[50%] min-[561px]:top-[50%] min-[561px]:max-h-[85vh] min-[561px]:translate-x-[-50%] min-[561px]:translate-y-[-50%] min-[561px]:rounded-xl min-[561px]:border";

/** Horizontal gutters for every part of a moment: band, body and footer. */
export const MOMENT_GUTTER = "px-4 min-[561px]:px-8";

/** The line over the title: which dialog this is. */
export const MOMENT_EYEBROW = "text-xs font-normal leading-4 tracking-normal text-[var(--color-text-tertiary)]";

/** A section heading, as on the Overview. */
export const MOMENT_HEADING =
  "text-base font-semibold leading-6 tracking-tight text-[var(--color-text-primary)]";

/** Body copy: ledes, row titles, highlight titles. */
export const MOMENT_BODY = "text-[15px] leading-6";

/** Secondary copy under a row or figure. */
export const MOMENT_CAPTION = "text-xs leading-5 text-[var(--color-text-secondary)] [text-wrap:pretty]";

/** A counted figure: one size across both moments. */
export const MOMENT_FIGURE =
  "text-[18px] font-semibold leading-6 tabular-nums tracking-tight text-[var(--color-text-primary)]";

/** A short fade and a 4px rise, eased out; reduced motion skips it. */
export const MOMENT_ENTER =
  "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-bottom-1 motion-safe:duration-200 motion-safe:ease-out";

/** The title, balanced so no word sits alone on the last line. */
export const MOMENT_DISPLAY =
  "text-[22px] font-semibold leading-7 tracking-tight text-[var(--color-text-primary)] [text-wrap:balance]";

/** Rows parted by hairlines, with one above and one below. */
export const MOMENT_LIST =
  "divide-y divide-[var(--color-border-default)] border-y border-[var(--color-border-default)]";

/** A quiet text action: links and copy buttons inside a moment. */
export const MOMENT_LINK =
  `rounded text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${INLINE_LINK}`;

export type MomentTone = keyof typeof MOMENT_ART;

/** The top of a moment dialog: the art, then the heading on the plain ground. */
export function MomentBand({ tone, children }: { tone: MomentTone; children: ReactNode }) {
  return (
    <header className="shrink-0">
      <div
        aria-hidden
        className="h-20 bg-cover bg-center [image-rendering:pixelated] min-[561px]:h-28"
        style={{ backgroundImage: `url(${MOMENT_ART[tone]})` }}
      />
      <div className={cn("pt-5", MOMENT_GUTTER)}>{children}</div>
    </header>
  );
}
