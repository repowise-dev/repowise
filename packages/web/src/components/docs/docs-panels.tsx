"use client";

import { useLayoutEffect, useState } from "react";
import { TREE_COLUMN } from "@repowise-dev/ui/docs/tree-toggle";

/** The pages-tree toggle lives in the shared UI package, so the webview and
 *  the web read the same control; its labels arrive as props here. */
export { TREE_COLUMN, TreeToggle } from "@repowise-dev/ui/docs/tree-toggle";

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
