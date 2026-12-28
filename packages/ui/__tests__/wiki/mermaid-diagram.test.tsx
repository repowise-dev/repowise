import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MermaidDiagram } from "../../src/wiki/mermaid-diagram.js";
import { estimateDiagramSize, orientForColumn } from "../../src/wiki/mermaid-size.js";

const mermaid = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async () => ({
    svg: '<svg viewBox="0 0 40 20" width="40" height="20"><style>.node rect { fill: var(--color-bg-elevated); stroke: var(--missing, #123456); }</style><g class="node"><rect/><text>var(--label)</text></g></svg>',
  })),
}));
vi.mock("mermaid", () => ({ default: mermaid }));
vi.stubGlobal(
  "ResizeObserver",
  class {
    observe() {}
    disconnect() {}
  },
);

async function themeCSS(): Promise<string> {
  render(<MermaidDiagram chart={"flowchart TB\n  a --> b"} />);
  await waitFor(() => expect(mermaid.initialize).toHaveBeenCalled());
  return mermaid.initialize.mock.calls.at(-1)![0].themeCSS as string;
}

describe("MermaidDiagram theme", () => {
  it("styles no node by position", async () => {
    // A linked node sits alone in its <a>, so a :first-of-type "entry node"
    // rule matched every linked node, and repainted one label in the fill's
    // own ink, which left a blank pill.
    const css = await themeCSS();
    expect(css).not.toMatch(/first-of-type|first-child|nth-/);
  });

  it("paints from theme tokens, never a fixed or accent fill", async () => {
    const css = await themeCSS();
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b/i);
    expect(css).not.toContain("--color-accent-fill");
    expect(css).toContain("fill: var(--color-bg-elevated)");
    expect(css).toContain("color: var(--color-text-primary)");
  });
});

describe("MermaidDiagram space", () => {
  it("holds an estimated space until the drawing lands, then shows the drawing in its place", async () => {
    render(<MermaidDiagram chart={"flowchart TB\n  reserve_a --> reserve_b"} />);
    const frame = screen.getAllByRole("img", { name: "Mermaid diagram" }).at(-1)!;
    const silhouette = frame.querySelector("[data-skeleton]") as HTMLElement;
    expect(silhouette).toBeTruthy();
    expect(silhouette.style.aspectRatio).toMatch(/^\d+(\.\d+)? \/ \d+(\.\d+)?$/);
    await waitFor(() => expect(frame.querySelector("[data-skeleton]")).toBeNull());
    expect(frame.querySelector("svg")).toBeTruthy();
  });
});

describe("estimateDiagramSize", () => {
  it("reads a left-to-right chain as wide and short, and top-down as tall", () => {
    const lr = estimateDiagramSize('flowchart LR\n  A["Alpha"] --> B["Beta"] --> C["Gamma"] --> D["Delta"]');
    const tb = estimateDiagramSize('flowchart TB\n  A["Alpha"] --> B["Beta"] --> C["Gamma"] --> D["Delta"]');
    expect(lr.w).toBeGreaterThan(lr.h * 3);
    expect(tb.h).toBeGreaterThan(tb.w);
  });

  it("widens a rank for every node that shares it, and reads labels, not ids", () => {
    const one = estimateDiagramSize("flowchart LR\n  A --> B");
    const fan = estimateDiagramSize("flowchart LR\n  A --> B\n  A --> C\n  A --> D");
    expect(fan.h).toBeGreaterThan(one.h);
    const long = estimateDiagramSize('flowchart LR\n  A["A much longer label here"] --> B');
    expect(long.w).toBeGreaterThan(one.w);
  });

  it("reads quoted labels whole and hyphenated ids that start with a keyword", () => {
    const parsed = estimateDiagramSize('flowchart LR\n  A["Parse (AST)"] --> B');
    const labelled = estimateDiagramSize('flowchart LR\n  A["Parse xASTx"] --> B');
    expect(parsed).toEqual(labelled);
    expect(estimateDiagramSize("flowchart LR\n  class-service --> db")).toEqual(
      estimateDiagramSize("flowchart LR\n  klass-service --> db"),
    );
  });

  it("fans an arrow out to every node of an & group", () => {
    const fan = estimateDiagramSize("flowchart TB\n  A --> B\n  A --> C\n  A --> D");
    expect(estimateDiagramSize("flowchart TB\n  A --> B & C & D")).toEqual(fan);
  });

  it("takes edge labels and dotted labels as arrows, never as nodes", () => {
    const plain = estimateDiagramSize("flowchart TB\n  A --> B");
    expect(estimateDiagramSize("flowchart TB\n  A -->|uses| B").w).toBe(plain.w);
    expect(estimateDiagramSize("flowchart TB\n  A -.contains.-> B").w).toBe(plain.w);
    expect(estimateDiagramSize("flowchart TB\n  A-->B")).toEqual(plain);
    expect(estimateDiagramSize("flowchart TB\n  A -- Yes --> B").w).toBe(plain.w);
    expect(estimateDiagramSize("graph TB;A-->B;")).toEqual(plain);
  });

  it("sizes a sequence diagram from its participants and messages", () => {
    const s = estimateDiagramSize("sequenceDiagram\n  participant A\n  participant B\n  A->>B: hi\n  B-->>A: back");
    expect(s).toEqual({ w: 320, h: 230 });
  });

  it("reads the kind past a directive, and gives a huge chart the ratio without ranking it", () => {
    expect(estimateDiagramSize("%%{init: {}}%%\nflowchart LR\n  A --> B")).toEqual(
      estimateDiagramSize("flowchart LR\n  A --> B"),
    );
    const chain = Array.from({ length: 5000 }, (_, i) => `  n${i + 1} --> n${i}`).join("\n");
    const huge = estimateDiagramSize(`flowchart TB\n${chain}`);
    expect(huge.h / huge.w).toBeCloseTo(0.62);
    const long = estimateDiagramSize(`flowchart TB\n  A["${"x".repeat(5000)} --> B`);
    expect(long.h / long.w).toBeCloseTo(0.62);
  });

  it("falls back to a column-wide ratio for kinds it does not lay out", () => {
    const pie = estimateDiagramSize('pie\n  "a": 1');
    expect(pie.h / pie.w).toBeCloseTo(0.5);
  });
});

describe("MermaidDiagram actions", () => {
  it("copies the Mermaid source", async () => {
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<MermaidDiagram chart={"flowchart TB\n  a --> b"} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy Mermaid source" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("flowchart TB\n  a --> b"));
    expect(await screen.findByRole("button", { name: "Mermaid source copied" })).toBeTruthy();
  });

  it("says when the copy fails", async () => {
    const writeText = vi.fn(async () => {
      throw new Error("denied");
    });
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<MermaidDiagram chart={"flowchart TB\n  a --> b"} />);
    fireEvent.click(screen.getAllByRole("button", { name: "Copy Mermaid source" })[0]!);
    expect(await screen.findByRole("button", { name: "Copy failed" })).toBeTruthy();
  });

  it("downloads a standalone SVG with the theme tokens resolved", async () => {
    document.documentElement.style.setProperty("--color-bg-elevated", "#eeeeee");
    document.documentElement.style.setProperty("--color-bg-surface", "#ffffff");
    const blobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return "blob:diagram";
    });
    Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<MermaidDiagram chart={"flowchart TB\n  a --> b"} />);
    const button = screen.getByRole("button", { name: "Download diagram as SVG" });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    expect(click).toHaveBeenCalled();
    // jsdom's Blob has no text(); FileReader reads it.
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blobs[0]!);
    });
    expect(blobs[0]!.type).toBe("image/svg+xml");
    expect(text.match(/xmlns="http:\/\/www\.w3\.org\/2000\/svg"/g)).toHaveLength(1);
    expect(text).toContain("fill: #eeeeee");
    expect(text).toContain("stroke: #123456");
    expect(text).toContain('fill="#ffffff"');
    expect(text).not.toContain("var(--color");
    expect(text).toContain("<text>var(--label)</text>");
    click.mockRestore();
  });
});

describe("orientForColumn", () => {
  const chain = (dir: string, n: number) =>
    `flowchart ${dir}\n` +
    Array.from({ length: n - 1 }, (_, i) => `  S${i}["Stage number ${i}"] -->|passes this on| S${i + 1}`).join("\n");

  it("turns a chain too wide to read, and leaves the rest of its source alone", () => {
    expect(orientForColumn(chain("LR", 8))).toBe(chain("TB", 8));
    const { w } = estimateDiagramSize(orientForColumn(chain("LR", 8)));
    expect(w).toBeLessThan(400);
  });

  it("keeps a chart that fits, a fan that turning would widen, and other kinds", () => {
    const fan =
      "flowchart LR\n" +
      Array.from({ length: 12 }, (_, i) => `  A["${"wide ".repeat(8)}"] --> B${i}["${"label ".repeat(8)}"]`).join("\n") +
      `\n  B0 -->|${"x".repeat(60)}| C\n  C -->|y| D`;
    for (const chart of [chain("LR", 3), fan, "sequenceDiagram\n  a->>b: hi", chain("TB", 8)]) {
      expect(orientForColumn(chart)).toBe(chart);
    }
  });
});
