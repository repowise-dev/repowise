import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MermaidDiagram } from "../../src/wiki/mermaid-diagram.js";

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
