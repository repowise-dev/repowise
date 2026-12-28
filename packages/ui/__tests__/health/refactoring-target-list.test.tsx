import { describe, it, expect } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import {
  RefactoringTargetList,
  type RefactoringTarget,
} from "../../src/health/refactoring-target-list.js";

const ROW_PAGE = 20;

function targets(n: number): RefactoringTarget[] {
  return Array.from({ length: n }, (_, i) => ({
    file_path: `src/f${String(i).padStart(3, "0")}.py`,
    score: 1.0,
    nloc: 900 - i,
    primary_biomarker: "brain_method",
    primary_severity: "high" as const,
    primary_reason: "Oversized, deeply-nested function.",
    primary_function: "_run",
    primary_line_start: 10,
    primary_line_end: 400,
    total_impact: 6.2,
    finding_count: 3,
    biomarkers: ["brain_method"],
    effort_bucket: "XL" as const,
    impact_per_effort: 1.24,
  }));
}

function renderedPaths(): string[] {
  return Array.from(document.querySelectorAll("[data-health-work-item]")).map(
    (el) => el.getAttribute("data-health-work-item") ?? "",
  );
}

describe("RefactoringTargetList paging", () => {
  it("mounts a page of rows, not the whole queue", () => {
    render(<RefactoringTargetList targets={targets(500)} />);
    expect(renderedPaths()).toHaveLength(ROW_PAGE);
    expect(renderedPaths()[0]).toBe("src/f000.py");
  });

  it("says how many are left and reveals another page per click", () => {
    render(<RefactoringTargetList targets={targets(50)} />);
    expect(screen.getByText(/Show 20 more \(30 remaining\)/, { selector: "button" })).toBeInTheDocument();

    fireEvent.click(screen.getByText(/Show 20 more/, { selector: "button" }));
    expect(renderedPaths()).toHaveLength(40);

    // The last page is short, and the control says so rather than over-promising.
    fireEvent.click(screen.getByText(/Show 10 more \(10 remaining\)/, { selector: "button" }));
    expect(renderedPaths()).toHaveLength(50);
    expect(screen.queryByText(/Show .* more/, { selector: "button" })).not.toBeInTheDocument();
  });

  it("shows a short list whole, with no control", () => {
    render(<RefactoringTargetList targets={targets(3)} />);
    expect(renderedPaths()).toHaveLength(3);
    expect(screen.queryByText(/remaining/, { selector: "button" })).not.toBeInTheDocument();
  });

  it("opens enough pages to reach a highlighted target past the window", () => {
    // The quadrant highlights by file path and the row carries the only DOM
    // anchor for it, so a click on a deep dot would otherwise scroll to a node
    // that was never mounted — a silent no-op, and the failure a naive cap
    // introduces.
    render(<RefactoringTargetList targets={targets(300)} highlightedPath="src/f210.py" />);
    expect(renderedPaths()).toContain("src/f210.py");
    // Rounded up to a whole page, not "everything up to it".
    expect(renderedPaths()).toHaveLength(220);
  });

  it("returns to the first page when the list changes", () => {
    // Re-filtering is a new question; leaving the reader three pages deep in
    // results they have not seen is worse than the scroll they lose.
    const { rerender } = render(<RefactoringTargetList targets={targets(300)} />);
    fireEvent.click(screen.getByText(/Show 20 more/, { selector: "button" }));
    expect(renderedPaths()).toHaveLength(40);

    rerender(<RefactoringTargetList targets={targets(300).slice(10)} />);
    expect(renderedPaths()).toHaveLength(ROW_PAGE);
  });

  it("still shows the empty state", () => {
    render(<RefactoringTargetList targets={[]} emptyMessage="Nothing here." />);
    expect(screen.getByText("Nothing here.")).toBeInTheDocument();
  });
});
