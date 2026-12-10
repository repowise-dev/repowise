// @vitest-environment jsdom

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useSidebarCollapsed } from "./use-sidebar-collapsed";

const KEY = "repowise_sidebar_collapsed";

/** A matchMedia whose `matches` the test flips, firing "change" like a resize. */
function mockViewport(wide: boolean) {
  const listeners = new Set<() => void>();
  const mq = {
    matches: wide,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  };
  window.matchMedia = (() => mq) as unknown as typeof window.matchMedia;
  return (next: boolean) => {
    mq.matches = next;
    listeners.forEach((fn) => fn());
  };
}

describe("useSidebarCollapsed", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => localStorage.clear());

  it("is full from lg and the icon rail below it until someone chooses", () => {
    const resize = mockViewport(true);
    const { result } = renderHook(() => useSidebarCollapsed());
    expect(result.current[0]).toBe(false);
    act(() => resize(false));
    expect(result.current[0]).toBe(true);
    act(() => resize(true));
    expect(result.current[0]).toBe(false);
  });

  it("keeps a toggled choice across reloads and at every width", () => {
    const resize = mockViewport(true);
    const first = renderHook(() => useSidebarCollapsed());
    act(() => first.result.current[1]());
    expect(first.result.current[0]).toBe(true);
    expect(localStorage.getItem(KEY)).toBe("1");
    act(() => resize(true));
    expect(first.result.current[0]).toBe(true);
    first.unmount();

    // A reload on a narrow window after choosing the full sidebar there.
    localStorage.setItem(KEY, "0");
    mockViewport(false);
    const second = renderHook(() => useSidebarCollapsed());
    expect(second.result.current[0]).toBe(false);
  });
});
