import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { FilesTable } from "../../src/files/files-table.js";
import type { FileRow } from "@repowise-dev/types/files";

function row(overrides: Partial<FileRow> = {}): FileRow {
  return {
    file_path: "src/foo.ts",
    language: "typescript",
    loc: 100,
    symbol_count: 4,
    pagerank_pct: 50,
    in_degree: 2,
    out_degree: 3,
    defect_score: 9,
    maintainability_score: 9,
    performance_score: 9,
    churn_pct: 20,
    commit_count: 10,
    last_commit_at: null,
    coverage_pct: 80,
    is_test: false,
    is_entry_point: false,
    community_id: 0,
    ...overrides,
  };
}

function renderTable(files: FileRow[]) {
  return render(
    <FilesTable
      files={files}
      fileHref={(p) => `/f/${p}`}
      sortKey="name"
      sortDir="asc"
      onSort={vi.fn()}
    />,
  );
}

describe("FilesTable row marks", () => {
  it("exposes the entry point icon's name, with a tooltip of the same word", () => {
    renderTable([row({ file_path: "src/main.ts", is_entry_point: true })]);

    const mark = screen.getByRole("img", { name: "Entry point" });
    expect(mark.getAttribute("title")).toBe("Entry point");
  });

  it("exposes the test icon's name, with a tooltip of the same word", () => {
    renderTable([row({ file_path: "src/foo.test.ts", is_test: true })]);

    const mark = screen.getByRole("img", { name: "Test file" });
    expect(mark.getAttribute("title")).toBe("Test file");
  });

  it("exposes no mark name on a plain row", () => {
    renderTable([row({ file_path: "src/plain.ts" })]);

    expect(screen.queryByRole("img", { name: "Entry point" })).toBeNull();
    expect(screen.queryByRole("img", { name: "Test file" })).toBeNull();
  });
});
