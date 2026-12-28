// @vitest-environment jsdom

import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { TreeToggle, useDocsPanels } from "./docs-panels";

/** matchMedia per query; `resize` flips them and fires "change". */
function mockViewport(width: number) {
  const lists: { min: number; matches: boolean; fns: Set<() => void> }[] = [];
  window.matchMedia = ((q: string) => {
    const min = Number(/min-width:\s*(\d+)/.exec(q)?.[1] ?? 0);
    const mq = { min, matches: width >= min, fns: new Set<() => void>() };
    lists.push(mq);
    return {
      get matches() {
        return mq.matches;
      },
      addEventListener: (_: string, fn: () => void) => mq.fns.add(fn),
      removeEventListener: (_: string, fn: () => void) => mq.fns.delete(fn),
    };
  }) as unknown as typeof window.matchMedia;
  return (next: number) => {
    for (const mq of lists) {
      const was = mq.matches;
      mq.matches = next >= mq.min;
      if (was !== mq.matches) mq.fns.forEach((fn) => fn());
    }
  };
}

describe("useDocsPanels", () => {
  afterEach(cleanup);

  it("opens the tree as a column from lg and keeps it closed below", () => {
    mockViewport(1280);
    expect(renderHook(() => useDocsPanels()).result.current.treePanelOpen).toBe(true);
    mockViewport(390);
    const { result } = renderHook(() => useDocsPanels());
    expect(result.current.treePanelOpen).toBe(false);
    expect(result.current.sidebarOpen).toBe(false);
  });

  it("marks an open tree below lg as a drawer", () => {
    mockViewport(768);
    const { result } = renderHook(() => useDocsPanels());
    act(() => result.current.setTreeOpen(true));
    expect(result.current.treeDrawerOpen).toBe(true);
  });

  it("hands the tree back to the breakpoint when the window crosses lg", () => {
    const resize = mockViewport(1280);
    const { result } = renderHook(() => useDocsPanels());
    act(() => result.current.setTreeOpen(true));
    // Narrowed: the column does not turn into a drawer over the reader.
    act(() => resize(800));
    expect(result.current.treePanelOpen).toBe(false);
    expect(result.current.treeDrawerOpen).toBe(false);
    act(() => resize(1440));
    expect(result.current.treePanelOpen).toBe(true);
  });
});

describe("TreeToggle", () => {
  afterEach(cleanup);

  it("names the pages visibly and says whether the tree is open", () => {
    render(<TreeToggle open={false} onToggle={() => {}} />);
    const button = screen.getByRole("button", { name: "Show pages tree" });
    expect(button.textContent).toBe("Pages");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(button.getAttribute("aria-controls")).toBe("docs-pages-tree");
  });
});
