import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import axe from "axe-core";
import { HealthChange, HealthChangeStrip, readHealthChange } from "../../src/health/health-change.js";

describe("readHealthChange", () => {
  it("names each state in words, with the band word first", () => {
    expect(readHealthChange(5.1, 5.1)).toMatchObject({ kind: "held", words: "Needs work · held", warn: false });
    expect(readHealthChange(6.4, 6.1)).toMatchObject({ kind: "fell", delta: -0.3, words: "Fair · down 0.3", warn: true });
    expect(readHealthChange(4.2, 4.6)).toMatchObject({ kind: "rose", delta: 0.4, words: "Needs work · up 0.4", warn: false });
    expect(readHealthChange(null, 7.2)).toMatchObject({ kind: "new", words: "Good · new file" });
    expect(readHealthChange(9, 9, { isTest: true })).toMatchObject({ kind: "held", words: "Excellent · test file" });
    expect(readHealthChange(6, null)).toMatchObject({ kind: "unscored", words: "not scored" });
  });

  it("compares the printed figures, so a move too small to show reads as held", () => {
    expect(readHealthChange(5.14, 5.11)).toMatchObject({ kind: "held", delta: 0 });
    // A test file that moved says both.
    expect(readHealthChange(9, 8.5, { isTest: true }).words).toBe("Excellent · down 0.5 · test file");
  });

  it("says the whole reading in one sentence for assistive tech", () => {
    expect(readHealthChange(6.4, 6.1).label).toBe("Health 6.4 before, 6.1 after, down 0.3, Fair");
    expect(readHealthChange(null, 7.2).label).toBe("New file, health 7.2 of 10, Good");
  });
});

describe("HealthChangeStrip", () => {
  const ROWS = [
    { path: "core/code_origin.py", before: 5.1, after: 5.1, href: "/f/code_origin" },
    { path: "server/handler.py", before: 6.4, after: 6.1 },
    { path: "core/new_reader.py", before: null, after: 7.2 },
    { path: "tests/unit/test_code_origin.py", before: 9, after: 9, isTest: true },
  ];

  it("lists every file with its reading, never by colour alone", () => {
    render(<HealthChangeStrip rows={ROWS} />);
    const list = screen.getByRole("list", { name: "Health of changed files" });
    expect(list.querySelectorAll("li")).toHaveLength(4);
    expect(screen.getByText("Health 6.4 before, 6.1 after, down 0.3, Fair")).toBeInTheDocument();
    expect(screen.getByText("Fair · down 0.3")).toBeInTheDocument();
    expect(screen.getByText("Excellent · test file")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /code_origin\.py/ })).toHaveAttribute("href", "/f/code_origin");
  });

  it("renders nothing without rows", () => {
    const { container } = render(<HealthChangeStrip rows={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("passes axe", async () => {
    render(
      <>
        <HealthChangeStrip rows={ROWS} />
        <HealthChange before={6.4} after={6.1} />
      </>,
    );
    const r = await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
    expect(r.violations.map((v) => v.id)).toEqual([]);
  });
});
