// @vitest-environment jsdom

import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PageTransition } from "./page-transition";

const navigation = vi.hoisted(() => ({ pathname: "/repos/r1/chat" }));
const motionPref = vi.hoisted(() => ({ reduced: false }));
const lastMotion = vi.hoisted(() => ({ props: {} as Record<string, unknown> }));

vi.mock("next/navigation", () => ({ usePathname: () => navigation.pathname }));
vi.mock("framer-motion", () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  useReducedMotion: () => motionPref.reduced,
  motion: {
    div: ({ children, initial, animate: _animate, exit, transition, ...props }: React.HTMLAttributes<HTMLDivElement> & { initial?: unknown; animate?: unknown; exit?: unknown; transition?: unknown }) => {
      lastMotion.props = { initial, exit, transition };
      return <div data-testid="transition" {...props}>{children}</div>;
    },
  },
}));

afterEach(() => {
  cleanup();
  motionPref.reduced = false;
});

describe("PageTransition", () => {
  it("moves nothing when the reader asks for reduced motion", () => {
    motionPref.reduced = true;
    render(<PageTransition>Page</PageTransition>);
    expect(lastMotion.props).toEqual({ initial: false, exit: { opacity: 1 }, transition: { duration: 0 } });
  });

  it("locks the chat workspace to the available viewport", () => {
    render(<PageTransition>Chat</PageTransition>);
    expect(screen.getByTestId("transition").className).toContain("min-h-0");
    expect(screen.getByTestId("transition").className).toContain("overflow-hidden");
  });

  it("locks the Docs reader so its tree and article scroll independently", () => {
    navigation.pathname = "/repos/r1/docs";
    render(<PageTransition>Docs</PageTransition>);
    expect(screen.getByTestId("transition").className).toContain("min-h-0");
    expect(screen.getByTestId("transition").className).toContain("overflow-hidden");
  });

  it("locks the Knowledge Graph so its canvas fills the viewport height", () => {
    navigation.pathname = "/repos/r1/knowledge-graph";
    render(<PageTransition>Map</PageTransition>);
    expect(screen.getByTestId("transition").className).toContain("min-h-0");
    expect(screen.getByTestId("transition").className).toContain("overflow-hidden");
  });

  it("keeps ordinary document routes eligible for main-page scrolling", () => {
    navigation.pathname = "/repos/r1/files";
    render(<PageTransition>Files</PageTransition>);
    expect(screen.getByTestId("transition").className).not.toContain("overflow-hidden");
  });
});
