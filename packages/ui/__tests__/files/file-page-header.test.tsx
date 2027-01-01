import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { FilePageHeader, fileSummary } from "../../src/files/file-page-header.js";
import { fileTabsFor, resolveFileTab } from "../../src/files/file-page-tabs.js";
import type { FileDetailHealth, FileDetailResponse } from "@repowise-dev/types/files";

const NO_HEALTH_YET: FileDetailHealth = { metric: null, breakdown: null, findings: [], trend: null, signals: null };

function makeData(overrides: Partial<FileDetailResponse> = {}): FileDetailResponse {
  return {
    file_path: "packages/ui/src/files/file-page.tsx",
    wiki_page: null,
    health: NO_HEALTH_YET,
    git: null,
    coverage: null,
    graph: null,
    symbols: [],
    function_blame: [],
    governing_decisions: [],
    dead_code: [],
    ...overrides,
  } as unknown as FileDetailResponse;
}

function metric(score: number) {
  return {
    file_path: "packages/ui/src/files/file-page.tsx",
    score,
    max_ccn: 4,
    max_nesting: 2,
    nloc: 245,
    has_test_file: true,
    line_coverage_pct: null,
    module: null,
    duplication_pct: null,
  };
}

describe("FilePageHeader health band", () => {
  it("bands a 6.9 as Fair, the way every other surface does", () => {
    // The trap this replaced: a presentation ramp of its own, so the same file
    // read one way here and another on the treemap that links to it.
    render(
      <FilePageHeader
        data={makeData({ health: { ...NO_HEALTH_YET, metric: metric(6.9) } })}
        linkPrefix="/repos/r1"
      />,
    );
    expect(screen.getByText("6.9")).toBeTruthy();
    expect(screen.getByText("Fair")).toBeTruthy();
  });

  it("bands an 8.0 as Good", () => {
    render(
      <FilePageHeader
        data={makeData({ health: { ...NO_HEALTH_YET, metric: metric(8.0) } })}
        linkPrefix="/repos/r1"
      />,
    );
    expect(screen.getByText("Good")).toBeTruthy();
  });

  it("renders the path without truncating it", () => {
    render(<FilePageHeader data={makeData()} linkPrefix="/repos/r1" />);
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("packages/ui/src/files/file-page.tsx");
  });
});

describe("FilePageHeader marks", () => {
  it("renders no marker row for a file with nothing to report", () => {
    render(<FilePageHeader data={makeData()} linkPrefix="/repos/r1" />);
    expect(screen.queryByText("Hotspot")).toBeNull();
    expect(screen.queryByText("Entry point")).toBeNull();
  });

  it("names every marker rather than collapsing them into one dot", () => {
    // A priority cascade drawn as a single mark is silent data loss: a file
    // that is both an entry point and a hotspot must report both.
    render(
      <FilePageHeader
        data={makeData({
          graph: {
            language: "typescript",
            is_entry_point: true,
            is_test: false,
            symbol_count: 12,
            pagerank: 0.001,
            pagerank_percentile: 88,
            in_degree: 3,
            out_degree: 9,
            community_id: 1,
            community_label: null,
            dependents: [],
            dependencies: [],
          },
          git: { is_hotspot: true } as never,
        })}
        linkPrefix="/repos/r1"
      />,
    );
    expect(screen.getByText("Entry point")).toBeTruthy();
    expect(screen.getByText("Hotspot")).toBeTruthy();
  });
});

describe("FilePageHeader documentation door", () => {
  // This link used to live inside the Doc tab, which made the file page's one
  // way back to the wiki reachable only from the tab that already renders the
  // wiki. In the header it is on screen from Health, Dependencies and the rest.
  it("offers the documentation page when there is one", () => {
    render(
      <FilePageHeader
        data={makeData()}
        linkPrefix="/repos/r1"
        wikiHref="/repos/r1/docs?page=file_page%3Aa.ts"
      />,
    );
    const link = screen.getByRole("link", { name: /Read in Docs/i });
    expect(link.getAttribute("href")).toBe("/repos/r1/docs?page=file_page%3Aa.ts");
  });

  it("names the surface, not the tab", () => {
    // "Documentation" is the tab, forty pixels below this and staying on the
    // page. A door out wearing near enough the same name is two controls for
    // one subject; "Docs" is what the nav calls the place it goes.
    render(
      <FilePageHeader data={makeData()} linkPrefix="/repos/r1" wikiHref="/x" />,
    );
    expect(screen.queryByRole("link", { name: /Documentation/i })).toBeNull();
  });

  it("renders no door when the file has no page", () => {
    // Rule 21. The docs reader replies to a `?page=` it cannot find by naming
    // the missing page, which is a fine answer to a reader who typed it and a
    // poor one to a link this header offered — and here we already know.
    render(<FilePageHeader data={makeData()} linkPrefix="/repos/r1" />);
    expect(screen.queryByRole("link", { name: /Read in Docs/i })).toBeNull();
  });
});

describe("FilePageHeader owner shares", () => {
  function owned(git: Record<string, unknown>) {
    return makeData({
      git: { primary_owner: "Ada", commit_count_total: 40, ...git } as never,
    });
  }

  it("labels the line share and the commit share apart", () => {
    render(
      <FilePageHeader
        data={owned({ primary_owner_line_pct: 0.45, primary_owner_commit_pct: 0.6 })}
        linkPrefix="/repos/r1"
      />,
    );
    expect(
      screen.getByText(/\(45% of current lines, 60% of commits\), across 40 commits\./),
    ).toBeTruthy();
  });

  it("keeps the commit share alone when blame did not run", () => {
    render(
      <FilePageHeader
        data={owned({ primary_owner_line_pct: null, primary_owner_commit_pct: 0.6 })}
        linkPrefix="/repos/r1"
      />,
    );
    expect(screen.getByText(/\(60% of commits\)/)).toBeTruthy();
    expect(screen.queryByText(/current lines/)).toBeNull();
  });
});

describe("a file without a health block", () => {
  const data = makeData({ health: null, file_path: "config/app.toml" });

  it("renders its header without a word about health", () => {
    const { container } = render(<FilePageHeader data={data} linkPrefix="/repos/r1" />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("config/app.toml");
    expect(container.textContent).not.toMatch(/health|score|finding|out of 10|Lines|Tests/i);
  });

  it("has no Health tab, and a link to it opens Overview", () => {
    const tabs = fileTabsFor(data);
    expect(tabs.map((tab) => tab.id)).not.toContain("health");
    expect(resolveFileTab("health", tabs)).toBe("overview");
  });
});

describe("fileTabsFor", () => {
  it("badges only what there is something to say about", () => {
    const tabs = fileTabsFor(makeData());
    expect(tabs.find((t) => t.id === "health")?.badge).toBeUndefined();
    expect(tabs.find((t) => t.id === "coverage")?.badge).toBeUndefined();
    expect(tabs.find((t) => t.id === "decisions")).toBeUndefined();
  });

  it("carries the finding count and coverage percentage as figures", () => {
    const tabs = fileTabsFor(
      makeData({
        health: { ...NO_HEALTH_YET, findings: [{}, {}, {}] as never },
        coverage: { line_coverage_pct: 61.4 } as never,
      }),
    );
    expect(tabs.find((t) => t.id === "health")?.badge).toBe(3);
    expect(tabs.find((t) => t.id === "coverage")?.badge).toBe("61%");
  });
});

it("names a file's language the way a reader writes it", () => {
  const data = makeData({ file_path: "src/Api.cs", graph: { language: "csharp" } as never });
  expect(fileSummary(data)).toMatch(/^Undocumented C# file Api\.cs/);
  const fsharp = makeData({ file_path: "src/Api.fs", graph: { language: "fsharp" } as never });
  expect(fileSummary(fsharp)).toMatch(/^Undocumented F# file Api\.fs/);
  const unknown = makeData({ file_path: "LICENSE", graph: { language: "unknown" } as never });
  expect(fileSummary(unknown)).toMatch(/^Undocumented file LICENSE/);
});

it("describes repository Markdown without attributing it to Repowise", () => {
  const data = makeData({ file_path: "docs/Guide.MarkDown" });
  expect(fileSummary(data)).toBe("Markdown file Guide.MarkDown.");
  expect(fileTabsFor(data).find((tab) => tab.id === "doc")?.blurb).toBe(
    "Markdown from the repository.",
  );
});
