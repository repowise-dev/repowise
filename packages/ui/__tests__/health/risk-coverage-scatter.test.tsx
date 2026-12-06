import { describe, it, expect } from "vitest";
import { render, fireEvent } from "@testing-library/react";
import {
  RiskCoverageScatter,
  type RiskCoveragePoint,
} from "../../src/health/risk-coverage-scatter.js";

const QUADRANT_CAPTIONS = [
  "Risky, needs tests",
  "Sweet spot",
  "Critical hotspot",
  "Tested but messy",
];

const INFERRED_CAPTION = "Weak, and nothing runs it";

const MEASURED_POINTS: RiskCoveragePoint[] = [
  { file_path: "a.ts", health_score: 9, line_coverage_pct: 90, nloc: 100 },
  { file_path: "b.ts", health_score: 3, line_coverage_pct: 10, nloc: 25 },
  { file_path: "c.ts", health_score: 5, line_coverage_pct: 50, nloc: 50 },
];

const INFERRED_POINTS: RiskCoveragePoint[] = [
  { file_path: "a.ts", health_score: 9, line_coverage_pct: null, nloc: 100, reached: true },
  { file_path: "b.ts", health_score: 3, line_coverage_pct: null, nloc: 25, reached: false },
];

function textNode(container: HTMLElement, label: string): SVGTextElement {
  const match = Array.from(container.querySelectorAll("text")).find(
    (node) => node.textContent === label,
  );
  expect(match, `text "${label}" should be rendered`).toBeDefined();
  return match as SVGTextElement;
}

function dotGroup(container: HTMLElement): Element {
  const group = container.querySelector("circle[data-file]")?.parentElement;
  expect(group).toBeTruthy();
  return group as Element;
}

function follows(reference: Node, node: Node): boolean {
  return Boolean(reference.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
}

function hoverRing(container: HTMLElement): Element | null {
  return container.querySelector("circle:not([data-file])");
}

describe("RiskCoverageScatter quadrant captions", () => {
  it("renders all four quadrant captions on the measured basis", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    for (const label of QUADRANT_CAPTIONS) {
      expect(textNode(container, label)).toBeInTheDocument();
    }
    expect(
      Array.from(container.querySelectorAll("text")).some(
        (node) => node.textContent === INFERRED_CAPTION,
      ),
    ).toBe(false);
  });

  it("draws every quadrant caption after the dot group so dots cannot cover them", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const group = dotGroup(container);
    for (const label of QUADRANT_CAPTIONS) {
      expect(follows(group, textNode(container, label)), label).toBe(true);
    }
  });

  it("draws the Sweet spot caption after the dot group", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    expect(follows(dotGroup(container), textNode(container, "Sweet spot"))).toBe(true);
  });

  it("gives every quadrant caption a background-coloured halo that ignores the pointer", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    for (const label of QUADRANT_CAPTIONS) {
      const node = textNode(container, label);
      expect(node.getAttribute("paint-order"), label).toBe("stroke");
      expect(node.getAttribute("stroke"), label).toBe("var(--color-bg-root)");
      expect(node.getAttribute("stroke-width"), label).toBe("5");
      expect(node.getAttribute("stroke-linejoin"), label).toBe("round");
      expect(node.getAttribute("pointer-events"), label).toBe("none");
    }
  });

  it("keeps axis labels free of the halo", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const axisLabel = textNode(container, "Line coverage");
    expect(axisLabel.getAttribute("stroke")).toBeNull();
    expect(axisLabel.getAttribute("paint-order")).toBeNull();
  });

  it("keeps the hover ring above the dots and the captions", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    expect(hoverRing(container)).toBeNull();

    fireEvent.mouseOver(container.querySelector('circle[data-file="a.ts"]')!);

    const ring = hoverRing(container);
    expect(ring).not.toBeNull();
    expect(ring!.getAttribute("pointer-events")).toBe("none");
    expect(follows(dotGroup(container), ring!)).toBe(true);
    for (const label of QUADRANT_CAPTIONS) {
      expect(follows(textNode(container, label), ring!), label).toBe(true);
    }
  });

  it("removes the hover ring when the pointer leaves", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const dot = container.querySelector('circle[data-file="a.ts"]')!;
    fireEvent.mouseOver(dot);
    expect(hoverRing(container)).not.toBeNull();
    fireEvent.mouseOut(dot);
    expect(hoverRing(container)).toBeNull();
  });

  it("places the hover ring on the hovered dot with a 1.5x radius", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const dot = container.querySelector('circle[data-file="b.ts"]')!;
    fireEvent.mouseOver(dot);
    const ring = hoverRing(container)!;
    expect(ring.getAttribute("cx")).toBe(dot.getAttribute("cx"));
    expect(ring.getAttribute("cy")).toBe(dot.getAttribute("cy"));
    expect(Number(ring.getAttribute("r"))).toBeCloseTo(Number(dot.getAttribute("r")) * 1.5, 5);
  });

  it("still selects a dot on click", () => {
    const selected: string[] = [];
    const { container } = render(
      <RiskCoverageScatter
        points={MEASURED_POINTS}
        onSelect={(p) => selected.push(p.file_path)}
      />,
    );
    fireEvent.click(container.querySelector('circle[data-file="c.ts"]')!);
    expect(selected).toEqual(["c.ts"]);
  });
});

describe("RiskCoverageScatter inferred basis", () => {
  it("omits the quadrant captions and keeps the single inferred caption before the dots", () => {
    const { container } = render(
      <RiskCoverageScatter points={INFERRED_POINTS} basis="inferred" />,
    );
    const texts = Array.from(container.querySelectorAll("text")).map((n) => n.textContent);
    for (const label of QUADRANT_CAPTIONS) {
      expect(texts).not.toContain(label);
    }
    const caption = textNode(container, INFERRED_CAPTION);
    expect(follows(caption, dotGroup(container))).toBe(true);
  });

  it("leaves the inferred caption without a halo", () => {
    const { container } = render(
      <RiskCoverageScatter points={INFERRED_POINTS} basis="inferred" />,
    );
    const caption = textNode(container, INFERRED_CAPTION);
    expect(caption.getAttribute("stroke")).toBeNull();
    expect(caption.getAttribute("paint-order")).toBeNull();
    expect(caption.getAttribute("pointer-events")).toBeNull();
  });

  it("keeps the hover ring on top of the dots", () => {
    const { container } = render(
      <RiskCoverageScatter points={INFERRED_POINTS} basis="inferred" />,
    );
    fireEvent.mouseOver(container.querySelector('circle[data-file="a.ts"]')!);
    const ring = hoverRing(container);
    expect(ring).not.toBeNull();
    expect(follows(dotGroup(container), ring!)).toBe(true);
  });
});

describe("RiskCoverageScatter dot geometry", () => {
  it("places measured dots from the plot scales", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const expected: Record<string, { cx: number; cy: number; r: number }> = {
      "a.ts": { cx: 36 + 0.9 * 848, cy: 22 + 0.1 * 286, r: 5 },
      "b.ts": { cx: 36 + 0.1 * 848, cy: 22 + 0.7 * 286, r: 1.5 + Math.sqrt(0.25) * 3.5 },
      "c.ts": { cx: 36 + 0.5 * 848, cy: 22 + 0.5 * 286, r: 1.5 + Math.sqrt(0.5) * 3.5 },
    };
    for (const [file, want] of Object.entries(expected)) {
      const dot = container.querySelector(`circle[data-file="${file}"]`)!;
      expect(Number(dot.getAttribute("cx")), `${file} cx`).toBeCloseTo(want.cx, 6);
      expect(Number(dot.getAttribute("cy")), `${file} cy`).toBeCloseTo(want.cy, 6);
      expect(Number(dot.getAttribute("r")), `${file} r`).toBeCloseTo(want.r, 6);
    }
  });

  it("scales the plot with a custom height", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} height={200} />);
    const dot = container.querySelector('circle[data-file="a.ts"]')!;
    expect(Number(dot.getAttribute("cy"))).toBeCloseTo(22 + 0.1 * (200 - 22 - 32), 6);
  });

  it("keeps dot positions identical across hover", () => {
    const { container } = render(<RiskCoverageScatter points={MEASURED_POINTS} />);
    const snapshot = () =>
      Array.from(container.querySelectorAll("circle[data-file]")).map((c) => [
        c.getAttribute("data-file"),
        c.getAttribute("cx"),
        c.getAttribute("cy"),
        c.getAttribute("r"),
      ]);
    const before = snapshot();
    fireEvent.mouseOver(container.querySelector('circle[data-file="a.ts"]')!);
    expect(snapshot()).toEqual(before);
  });

  it("places inferred dots inside their reached and unreached columns", () => {
    const { container } = render(
      <RiskCoverageScatter points={INFERRED_POINTS} basis="inferred" />,
    );
    const colLeft = 36 + 848 * 0.25;
    const colRight = 36 + 848 * 0.75;
    const swarm = 848 * 0.17;
    const reached = Number(container.querySelector('circle[data-file="a.ts"]')!.getAttribute("cx"));
    const unreached = Number(container.querySelector('circle[data-file="b.ts"]')!.getAttribute("cx"));
    expect(Math.abs(reached - colRight)).toBeLessThanOrEqual(swarm);
    expect(Math.abs(unreached - colLeft)).toBeLessThanOrEqual(swarm);
  });

  it("shows the empty state when no point carries a coverage figure", () => {
    const { container, getByText } = render(
      <RiskCoverageScatter
        points={[{ file_path: "a.ts", health_score: 9, line_coverage_pct: null, nloc: 10 }]}
      />,
    );
    expect(getByText(/nothing to plot/i)).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });
});
