// @vitest-environment jsdom

import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DocsExplorer } from "./docs-explorer";

const url = vi.hoisted(() => ({ params: new URLSearchParams() }));
const PAGES = [
  { id: "file_page:a.ts", page_type: "file_page", title: "a", target_path: "a.ts" },
  { id: "repo_overview:r", page_type: "repo_overview", title: "r", target_path: "r" },
];

vi.mock("next/navigation", () => ({
  useSearchParams: () => url.params,
  useRouter: () => ({ replace: vi.fn() }),
}));
vi.mock("next-intl", () => ({ useTranslations: () => (key: string) => key }));
vi.mock("swr", () => ({ default: () => ({ data: undefined, mutate: vi.fn() }) }));
vi.mock("@/lib/hooks/use-pages", () => ({ usePages: () => ({ pages: PAGES, mutate: vi.fn() }) }));
vi.mock("@/lib/hooks/use-bulk-generate", () => ({
  useBulkGenerate: () => ({ jobId: null, open: vi.fn() }),
}));
vi.mock("@/components/setup/page-step", () => ({
  usePageStepBand: () => ({ step: null, shown: false, settled: true, ownAskUp: false }),
}));
vi.mock("./docs-panels", () => ({
  TREE_COLUMN: "",
  TreeToggle: () => null,
  useDocsPanels: () => ({ setTreeOpen: vi.fn(), setSidebarOpen: vi.fn() }),
}));
vi.mock("./use-docs-copy", () => ({ useDocsTreeCopy: () => ({}) }));
vi.mock("./docs-header", () => ({ DocsHeader: () => null }));
vi.mock("./docs-viewer", () => ({ DocsViewer: () => null }));
vi.mock("./bulk-generate-dialogs", () => ({
  BulkGenerateDialogs: () => null,
  BulkWriteButton: () => null,
  NoProseNotice: () => null,
}));
vi.mock("@repowise-dev/ui/docs/docs-tree", () => ({ DocsTree: () => null }));
vi.mock("@repowise-dev/ui/docs/command-palette", () => ({ DocsCommandPalette: () => null }));

// Chat reads the open page from the URL, so the landing page must be in it.
describe("DocsExplorer page in the URL", () => {
  beforeEach(() => window.history.replaceState(null, "", "/repos/r/docs"));
  afterEach(cleanup);

  it("names the overview it opens by default and keeps the other params", () => {
    url.params = new URLSearchParams("reader=deep");
    render(<DocsExplorer repoId="r" />);
    const written = new URLSearchParams(window.location.search);
    expect(written.get("page")).toBe("repo_overview:r");
    expect(written.get("reader")).toBe("deep");
  });

  it("leaves a linked page alone", () => {
    url.params = new URLSearchParams("page=file_page:gone.ts");
    render(<DocsExplorer repoId="r" />);
    expect(window.location.search).toBe("");
  });
});
