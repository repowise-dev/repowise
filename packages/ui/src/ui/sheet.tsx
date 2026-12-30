"use client";

import * as React from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { cn } from "../lib/cn";

const Sheet = DialogPrimitive.Root;
const SheetTrigger = DialogPrimitive.Trigger;
const SheetClose = DialogPrimitive.Close;
const SheetPortal = DialogPrimitive.Portal;

/** What stands behind every sheet that takes the page over. */
export const SHEET_BACKDROP =
  "fixed inset-0 z-[var(--z-modal)] bg-black/40 backdrop-blur-[1px] data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0";

/** One width for every right-hand sheet. */
export const SIDE_SHEET_WIDTH = "md:max-w-[680px]";

/**
 * The ground of a right-hand sheet: the page's own plane, so it reads as more
 * of the page, parted from it by the hairline edge and the shadow. Two planes
 * sit too close to root to show inside it, so dark inset wells take the overlay
 * ground and hovers take the translucent selection wash.
 */
export const SIDE_SHEET_GROUND =
  "dark:[--color-bg-inset:var(--color-bg-overlay)] [--color-bg-elevated:var(--color-bg-selected)] bg-[var(--color-bg-root)]";

const SheetOverlay = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Overlay>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Overlay ref={ref} className={cn(SHEET_BACKDROP, className)} {...props} />
));
SheetOverlay.displayName = "SheetOverlay";

interface SheetContentProps
  extends React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> {
  side?: "left" | "right";
  /** Accessible name for the close button. Defaults to the navigation wording
   *  this component was written for; pass it when the sheet holds something
   *  else, so a screen reader is not told to "close navigation" on a detail
   *  panel. */
  closeLabel?: string;
}

const SheetContent = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Content>,
  SheetContentProps
>(({ className, children, side = "left", closeLabel = "Close navigation", ...props }, ref) => (
  <SheetPortal>
    <SheetOverlay />
    <DialogPrimitive.Content
      ref={ref}
      className={cn(
        "fixed z-[var(--z-modal)] flex flex-col shadow-2xl",
        "transition ease-in-out",
        "data-[state=open]:animate-in data-[state=closed]:animate-out",
        "data-[state=closed]:duration-200 data-[state=open]:duration-300",
        side === "left" && [
          "panel-surface inset-y-0 left-0 h-full w-[280px] border-r bg-[var(--color-bg-surface)] border-[var(--color-border-default)]",
          "data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left",
        ],
        side === "right" && [
          "inset-y-0 right-0 h-full w-full border-l border-[var(--color-border-default)]",
          SIDE_SHEET_WIDTH,
          SIDE_SHEET_GROUND,
          "data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right",
        ],
        className,
      )}
      {...props}
    >
      {children}
      <DialogPrimitive.Close
        className={cn(
          "absolute right-4 top-4 rounded-sm opacity-70 transition-opacity",
          "hover:opacity-100 focus:outline-none focus:ring-2 focus:ring-[var(--color-focus-ring)]",
          "disabled:pointer-events-none",
        )}
        aria-label={closeLabel}
      >
        <X className="h-5 w-5" />
      </DialogPrimitive.Close>
    </DialogPrimitive.Content>
  </SheetPortal>
));
SheetContent.displayName = "SheetContent";

const SheetHeader = ({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) => (
  <div className={cn("flex flex-col space-y-1.5 px-4 py-3", className)} {...props} />
);

const SheetTitle = React.forwardRef<
  React.ElementRef<typeof DialogPrimitive.Title>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={cn("text-sm font-semibold text-[var(--color-text-primary)]", className)}
    {...props}
  />
));
SheetTitle.displayName = "SheetTitle";

export { Sheet, SheetTrigger, SheetClose, SheetPortal, SheetOverlay, SheetContent, SheetHeader, SheetTitle };
