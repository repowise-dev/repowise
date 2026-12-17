/**
 * The file page's `?line=N` deep link: which tab's source carries the mark.
 * The panels themselves are tested in `@repowise-dev/ui`; this checks the
 * host decides from the tab the page actually opens on.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FileDetailResponse } from "@repowise-dev/types/files";

const mocks = vi.hoisted(() => ({
  getFileDetail: vi.fn(),
  getFileContent: vi.fn(),
  panelArgs: [] as Array<Record<string, unknown>>,
}));

vi.mock("@/lib/api/files", () => ({
  getFileDetail: mocks.getFileDetail,
  getFileContent: mocks.getFileContent,
}));
vi.mock("@repowise-dev/ui/files", async (importActual) => {
  const actual = await importActual<typeof import("@repowise-dev/ui/files")>();
  return {
    ...actual,
    buildFilePanels: (args: Parameters<typeof actual.buildFilePanels>[0]) => {
      mocks.panelArgs.push(args as unknown as Record<string, unknown>);
      return actual.buildFilePanels(args);
    },
  };
});

import FileEntityPage from "./page";

function makeDetail(overrides: Partial<FileDetailResponse> = {}): FileDetailResponse {
  return {
    file_path: "src/app.py",
    wiki_page: null,
    health: { metric: null, breakdown: null, findings: [], trend: null, signals: null },
    git: null,
    coverage: null,
    graph: null,
    symbols: [],
    function_blame: [],
    function_blame_count: 0,
    governing_decisions: [],
    dead_code: [],
    ...overrides,
  };
}

const SOURCE = "a = 1\nb = 2\nc = 3\n";

async function renderPage(tab?: string, line?: string, path = "src/app.py") {
  mocks.panelArgs.length = 0;
  const page = await FileEntityPage({
    params: Promise.resolve({ id: "repo-1", path: path.split("/") }),
    searchParams: Promise.resolve({ ...(tab ? { tab } : {}), ...(line ? { line } : {}) }),
  });
  return { ...mocks.panelArgs[0]!, ...page.props.children.props };
}

describe("file page ?line=N", () => {
  beforeEach(() => {
    mocks.getFileContent.mockResolvedValue(SOURCE);
  });

  it("shows the linked source when ?tab=decisions falls back to Overview", async () => {
    // No governing decisions, so the Decisions tab is not in the row.
    mocks.getFileDetail.mockResolvedValue(makeDetail());
    const args = await renderPage("decisions", "2");
    expect(args.sourceCodeHtml).toContain('data-line="2"');
    expect(args.highlightLine).toBe(2);
  });

  it("keeps the Overview source when the link opens another tab", async () => {
    // The host switches back to Overview client-side with `line` still in the URL.
    mocks.getFileDetail.mockResolvedValue(makeDetail());
    const args = await renderPage("health", "2");
    expect(args.sourceCodeHtml).toContain('data-line="2"');
  });

  it("still marks the line in a file past the highlight cap, as escaped plain text", async () => {
    mocks.getFileContent.mockResolvedValue(`a = 1\nb = "<x>"\n${"#".repeat(120_000)}\n`);
    mocks.getFileDetail.mockResolvedValue(makeDetail());
    const args = await renderPage(undefined, "2");
    expect(args.sourceCodeHtml).toContain('<span class="line" data-line="2">b = "&lt;x&gt;"</span>');
  });

  it("fetches no source without a line link", async () => {
    mocks.getFileContent.mockClear();
    mocks.getFileDetail.mockResolvedValue(makeDetail());
    const args = await renderPage("health");
    expect(args.sourceCodeHtml).toBeUndefined();
    expect(mocks.getFileContent).not.toHaveBeenCalled();
  });

  it("renders untinted source on Coverage for a file no test ran", async () => {
    mocks.getFileDetail.mockResolvedValue(
      makeDetail({
        coverage: {
          line_coverage_pct: 0,
          branch_coverage_pct: null,
          total_coverable_lines: 3,
          covered_line_count: 0,
          covered_lines: [],
          source_format: "lcov",
          ingested_at: null,
          ingested_commit_sha: null,
        },
      }),
    );
    const args = await renderPage("coverage", "3");
    expect(args.coverageCodeHtml).toContain('data-line="3"');
    expect(args.coverageCodeHtml).not.toContain("data-covered");
  });
});

describe("file page Markdown", () => {
  const path = "docs/guide.md";
  const wiki = {
    id: "wiki", title: "Guide", summary: "", content: "# Generated",
    freshness_status: "fresh", confidence: 1, human_notes: null, pinned: false, updated_at: null,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getFileContent.mockResolvedValue("# Guide");
    mocks.getFileDetail.mockResolvedValue(makeDetail({ file_path: path }));
  });

  it.each([path, "README.MD", "docs/guide.markdown", "Guide.MarkDown"])(
    "opens %s on Documentation with the file content",
    async (file_path) => {
      mocks.getFileDetail.mockResolvedValue(makeDetail({ file_path }));
      const page = await renderPage(undefined, undefined, file_path);
      expect(mocks.getFileContent).toHaveBeenCalledExactlyOnceWith("repo-1", file_path);
      expect(page.docSlot.props.content).toBe("# Guide");
      expect(page.docSlot.props.repositoryFile).toBe(true);
      expect(page.initialTab).toBe("doc");
      expect(page.refetchTabs).not.toContain("doc");
    },
  );

  it.each(["src/app.py", "README.mdx", "README.md.bak", "report.pdf"])(
    "ignores the language field for %s",
    async (file_path) => {
      mocks.getFileDetail.mockResolvedValue({
        ...makeDetail({ file_path }), graph: { language: "markdown" },
      });
      const page = await renderPage(undefined, undefined, file_path);
      expect(mocks.getFileContent).not.toHaveBeenCalled();
      expect(page.initialTab).toBe("overview");
      expect(page.docSlot).toBeUndefined();
      expect(page.refetchTabs).not.toContain("doc");
    },
  );

  it("accepts an empty document", async () => {
    mocks.getFileContent.mockResolvedValue("");
    const page = await renderPage(undefined, undefined, path);
    expect(page.initialTab).toBe("doc");
    expect(page.docSlot.props.content).toBe("");
  });

  it("reserves Documentation for a wiki even when slim omits its body", async () => {
    mocks.getFileDetail.mockResolvedValue(makeDetail({
      file_path: path, wiki_page: { ...wiki, content: "" },
    }));
    const page = await renderPage(undefined, undefined, path);
    expect(page.initialTab).toBe("overview");
    expect(page.repositoryMarkdown).toBe(false);
    expect(page.refetchTabs).toContain("doc");
    expect(page.docSlot).toBeUndefined();
    expect(mocks.getFileContent).not.toHaveBeenCalled();
  });

  it.each([undefined, "1"])("prefers the wiki with line %s", async (line) => {
    mocks.getFileDetail.mockResolvedValue(makeDetail({ file_path: path, wiki_page: wiki }));
    const page = await renderPage("doc", line, path);
    expect(page.docSlot.props.content).toBe(wiki.content);
    expect(page.docSlot.props.repositoryFile).toBe(false);
    expect(mocks.getFileContent).toHaveBeenCalledTimes(line ? 1 : 0);
  });

  it.each(["overview", "health"])("defers Documentation on %s", async (tab) => {
    const page = await renderPage(tab, undefined, path);
    expect(page.initialTab).toBe(tab);
    expect(page.repositoryMarkdown).toBe(true);
    expect(page.docSlot).toBeUndefined();
    expect(page.refetchTabs).toContain("doc");
    expect(mocks.getFileContent).not.toHaveBeenCalled();
  });

  it.each([undefined, "doc", "health", "coverage"])(
    "shares one source with a line link on %s",
    async (tab) => {
      const page = await renderPage(tab, "1", path);
      expect(page.initialTab).toBe(tab ?? "overview");
      expect(page.sourceCodeHtml).toContain('data-line="1"');
      expect(page.docSlot.props.content).toBe("# Guide");
      expect(page.docSlot.props.repositoryFile).toBe(true);
      expect(mocks.getFileContent).toHaveBeenCalledTimes(1);
    },
  );

  it("loads Documentation directly", async () => {
    const page = await renderPage("doc", undefined, path);
    expect(page.initialTab).toBe("doc");
    expect(page.docSlot.props.content).toBe("# Guide");
    expect(mocks.getFileContent).toHaveBeenCalledTimes(1);
  });

  it.each([undefined, "doc"])("handles a denied request on %s", async (tab) => {
    mocks.getFileContent.mockRejectedValue(new Error("403"));
    const page = await renderPage(tab, undefined, path);
    expect(page.initialTab).toBe(tab ?? "overview");
    expect(page.docSlot.props.role).toBe("alert");
    expect(page.refetchTabs).toContain("doc");
    expect(page.docSlot.props.children).toContain("Could not load");
    expect(mocks.getFileContent).toHaveBeenCalledTimes(1);
  });

  it("can recover on a later Documentation click", async () => {
    mocks.getFileContent.mockRejectedValueOnce(new Error("503"));
    const first = await renderPage(undefined, undefined, path);
    expect(first.refetchTabs).toContain("doc");
    expect(mocks.getFileContent).toHaveBeenCalledTimes(1);
    const retry = await renderPage("doc", undefined, path);
    expect(retry.docSlot.props.content).toBe("# Guide");
    expect(retry.refetchTabs).not.toContain("doc");
    expect(mocks.getFileContent).toHaveBeenCalledTimes(2);
  });

  it("does not retry a failed line request in the same render", async () => {
    mocks.getFileContent.mockRejectedValue(new Error("404"));
    const page = await renderPage(undefined, "1", path);
    expect(page.docSlot.props.role).toBe("alert");
    expect(mocks.getFileContent).toHaveBeenCalledTimes(1);
  });
});
