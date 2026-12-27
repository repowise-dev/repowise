import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { PLUGIN_MARKS, PluginMark } from "../../src/shared/plugin-mark";

describe("PluginMark", () => {
  it("draws a known mark in one ink on the 24x24 grid", () => {
    const { container } = render(<PluginMark mark="sentry" title="Sentry" />);
    const mark = screen.getByRole("img", { name: "Sentry" });
    expect(mark).toHaveAttribute("data-mark", "sentry");
    const svg = container.querySelector("svg")!;
    expect(svg.getAttribute("viewBox")).toBe("0 0 24 24");
    expect(svg.getAttribute("fill")).toBe("currentColor");
    expect(container.querySelector("path")!.getAttribute("d")).toBe(PLUGIN_MARKS.sentry.path);
  });

  it("falls back to a glyph for an unknown or missing id", () => {
    for (const mark of ["grafana", null, undefined, "toString"]) {
      const { unmount } = render(<PluginMark mark={mark} title="Plugin" />);
      expect(screen.getByRole("img", { name: "Plugin" })).toHaveAttribute("data-mark", "fallback");
      unmount();
    }
  });

  it("hovers a near-black brand to full ink, a legible one to its colour", () => {
    const { container: dark } = render(<PluginMark mark="github" title="GitHub" />);
    expect(dark.querySelector("svg")!.getAttribute("class")).toContain("hover:text-[var(--color-text-primary)]");
    const { container: blue } = render(<PluginMark mark="postgresql" title="PostgreSQL" />);
    expect(blue.querySelector("svg")!.getAttribute("class")).toContain("hover:text-[var(--brand)]");
  });

  it("carries the catalog's first-party marks", () => {
    expect(Object.keys(PLUGIN_MARKS).sort()).toEqual(["github", "linear", "opentelemetry", "postgresql", "sentry"]);
    for (const m of Object.values(PLUGIN_MARKS)) expect(m.hex).toMatch(/^#[0-9A-F]{6}$/);
  });
});
