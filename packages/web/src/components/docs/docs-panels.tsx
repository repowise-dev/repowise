"use client";

import { forwardRef, useLayoutEffect, useState } from "react";
import { PanelLeft, PanelLeftClose } from "lucide-react";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils/cn";

/** Where the pages tree becomes a column beside the reader: lg, the same
 *  breakpoint as the app sidebar's full width and every other side panel. */
export const TREE_COLUMN = "(min-width: 1024px)";
/** Where the reader draws its insights rail (`hidden 2xl:block`). */
const RAIL_COLUMN = "(min-width: 1536px)";

/**
 * Open state of the Docs page's two side panels: the pages tree and the
 * insights rail.
 *
 * Both default to whether the layout can afford them, not to `true`: the tree
 * from lg (below it the tree is a drawer over the reader), the rail from 2xl.
 * A manual toggle wins until the window crosses that breakpoint, which hands
 * the panel back to the default, so a tree opened as a column never turns into
 * a drawer over the reader on narrowing. The server cannot see the viewport,
 * so the default is CSS until hydration: `null` renders the tree hidden below
 * lg and as a column from lg (the rail is already `hidden 2xl:block`), and a
 * phone never paints an open drawer. The layout effect then takes the
 * breakpoint as state before paint; reading it during render failed hydration.
 */
export function useDocsPanels() {
  const [treeWide, setTreeWide] = useState<boolean | null>(null);
  const [treeChoice, setTreeOpen] = useState<boolean | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  useLayoutEffect(() => {
    const tree = window.matchMedia(TREE_COLUMN);
    const rail = window.matchMedia(RAIL_COLUMN);
    const onTree = () => {
      setTreeWide(tree.matches);
      setTreeOpen(null);
    };
    const onRail = () => setSidebarOpen(rail.matches);
    onTree();
    onRail();
    tree.addEventListener("change", onTree);
    rail.addEventListener("change", onRail);
    return () => {
      tree.removeEventListener("change", onTree);
      rail.removeEventListener("change", onRail);
    };
  }, []);
  const treePanelOpen = treeChoice ?? treeWide;
  return {
    /** `null` before hydration: open from lg, closed below it, by CSS. */
    treePanelOpen,
    /** Open below lg, where the tree covers the reader. */
    treeDrawerOpen: treePanelOpen === true && treeWide === false,
    setTreeOpen,
    sidebarOpen,
    setSidebarOpen,
  };
}

/**
 * The pages-tree toggle, the first control in the docs bar and in the row's
 * own flow: positioned over the bar it landed on the view switch at phone
 * widths. It names the pages ("Pages") wherever the tree is not already a
 * visible column, so a closed tree always has a labelled way back.
 */
export const TreeToggle = forwardRef<
  HTMLButtonElement,
  { open: boolean | null; onToggle: () => void }
>(function TreeToggle({ open, onToggle }, ref) {
  const t = useTranslations("docs");
  const label = open === false ? t("explorer.showTree") : t("explorer.hideTree");
  return (
    <button
      ref={ref}
      type="button"
      onClick={onToggle}
      aria-label={label}
      aria-expanded={open ?? undefined}
      aria-controls="docs-pages-tree"
      title={label}
      className={cn(
        "flex h-7 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-xs font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
        open && "bg-[var(--color-bg-elevated)] text-[var(--color-text-primary)] lg:bg-transparent",
      )}
    >
      {open === null ? (
        <>
          <PanelLeft className="h-3.5 w-3.5 lg:hidden" />
          <PanelLeftClose className="hidden h-3.5 w-3.5 lg:block" />
        </>
      ) : open ? (
        <PanelLeftClose className="h-3.5 w-3.5" />
      ) : (
        <PanelLeft className="h-3.5 w-3.5" />
      )}
      <span className={cn(open !== false && "lg:hidden")}>{t("explorer.pagesToggle")}</span>
    </button>
  );
});
