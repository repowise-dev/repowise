// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createTranslator, NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DocsTree } from "@repowise-dev/ui/docs/docs-tree";
import { DocsReader } from "@repowise-dev/ui/docs/docs-reader";
import { DEFAULT_PERSONA } from "@repowise-dev/ui/docs/reader-persona";
import type { DocPageSummary } from "@repowise-dev/types/docs";
import zhMessages from "../../../messages/zh-CN.json";
import enMessages from "../../../messages/en.json";
import { NoProseNotice } from "./bulk-generate-dialogs";
import { useDocsReaderCopy, useDocsTreeCopy } from "./use-docs-copy";

function page(overrides: Partial<DocPageSummary>): DocPageSummary {
  return {
    id: "file_page:a.py",
    repository_id: "r1",
    page_type: "file_page",
    title: "a.py",
    target_path: "a.py",
    source_hash: "h",
    model_name: "",
    provider_name: "template",
    input_tokens: 0,
    output_tokens: 0,
    cached_tokens: 0,
    generation_level: 1,
    version: 1,
    confidence: 1,
    freshness_status: "fresh",
    human_notes: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

const PAGES = [
  page({}),
  page({
    id: "symbol_spotlight:a.py::run",
    page_type: "symbol_spotlight",
    target_path: "a.py::run",
    title: "run",
    parent_page_id: "file_page:a.py",
  }),
  page({ id: "module_page:core", page_type: "module_page", target_path: "core", title: "Module: core" }),
];

function TranslatedTree() {
  return <DocsTree pages={PAGES} selectedPageId={null} onSelectPage={() => {}} copy={useDocsTreeCopy()} />;
}

function TranslatedMissingPage() {
  return (
    <DocsReader
      page={null}
      repoId="r1"
      persona={DEFAULT_PERSONA}
      sidebarOpen={false}
      buildPageHref={(id) => `?page=${id}`}
      missingPageId="file_page:src/gone.py"
      LinkComponent="a"
      copy={useDocsReaderCopy()}
    />
  );
}

function inLocale(locale: string, messages: Record<string, unknown>, ui: React.ReactNode) {
  return render(
    <NextIntlClientProvider locale={locale} messages={messages}>
      {ui}
    </NextIntlClientProvider>,
  );
}

describe("docs copy", () => {
  afterEach(() => {
    cleanup();
    // The tree remembers open folders; start each test with them closed.
    window.localStorage.clear();
  });

  it("renders the tree's own wording in zh-CN, counts included", () => {
    inLocale("zh-CN", zhMessages, <TranslatedTree />);
    expect(screen.getByPlaceholderText("搜索文档...")).toBeTruthy();
    // The count sits on the Files row inside the collapsed Reference folder.
    fireEvent.click(screen.getByText("参考"));
    expect(screen.getByText("1 个文件 · 1 个符号")).toBeTruthy();
    expect(screen.getByRole("button", { name: "1 个未撰写" })).toBeTruthy();
  });

  it("keeps the English plurals when the locale is en", () => {
    inLocale("en", enMessages, <TranslatedTree />);
    expect(screen.getByText("3 pages")).toBeTruthy();
    fireEvent.click(screen.getByText("Reference"));
    expect(screen.getByText("1 file · 1 symbol")).toBeTruthy();
  });

  it("names the missing page inside the translated sentence", () => {
    inLocale("zh-CN", zhMessages, <TranslatedMissingPage />);
    expect(screen.getByText("这里还没有页面")).toBeTruthy();
    expect(screen.getByText("src/gone.py")).toBeTruthy();
  });

  it("asks for a model once, with the write action beside it", () => {
    const onClick = vi.fn();
    inLocale("en", enMessages, <NoProseNotice pages={PAGES} count={83} running={false} onClick={onClick} />);
    expect(screen.getByText("Add a model to write the how and why on these pages.")).toBeTruthy();
    expect(screen.getByText(/83 pages are built from the index/)).toBeTruthy();
    // No source found here: no agent prompt, only the write action.
    expect(screen.queryByRole("button", { name: "Copy prompt" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Write with AI" }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("names a model found on this machine and leads with its agent prompt", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    inLocale(
      "en",
      enMessages,
      <NoProseNotice
        pages={PAGES}
        count={83}
        running={false}
        onClick={vi.fn()}
        ready={{ source: "Uses your Anthropic key", prompt: "Write the docs with a model." }}
      />,
    );
    expect(screen.getByText(/A model is ready\. Uses your Anthropic key\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith("Write the docs with a model."));
  });

  it("stays silent once any page carries model prose", () => {
    const written = page({ id: "module_page:x", page_type: "module_page", provider_name: "openai" });
    const { container } = inLocale(
      "en",
      enMessages,
      <NoProseNotice pages={[...PAGES, written]} count={1} running={false} onClick={vi.fn()} />,
    );
    expect(container.textContent).toBe("");
  });

  it("formats large docs tree header counts with thousands separators", () => {
    const tEn = createTranslator({ locale: "en", messages: enMessages, namespace: "docs.tree" });
    expect(tEn("summary.stale", { count: 1068 })).toBe("1,068 stale");
    expect(tEn("summary.outdated", { count: 1234 })).toBe("1,234 outdated");
    expect(tEn("summary.unwritten", { count: 2500 })).toBe("2,500 not written");
    expect(tEn("showMore", { next: 1000, remaining: 5421 })).toBe("Show 1,000 more (5,421 left)");
    expect(tEn("walkthroughs", { count: 1200 })).toBe("Walkthroughs (1,200)");
    expect(tEn("supportingPackages", { count: 1050 })).toBe("Supporting packages (1,050)");

    const tZh = createTranslator({ locale: "zh-CN", messages: zhMessages, namespace: "docs.tree" });
    expect(tZh("summary.stale", { count: 1068 })).toBe("1,068 个可能过时");
    expect(tZh("summary.outdated", { count: 1234 })).toBe("1,234 个已过时");
    expect(tZh("summary.unwritten", { count: 2500 })).toBe("2,500 个未撰写");
    expect(tZh("showMore", { next: 1000, remaining: 5421 })).toBe("再显示 1,000 个（还剩 5,421 个）");
    expect(tZh("walkthroughs", { count: 1200 })).toBe("流程讲解（1,200）");
    expect(tZh("supportingPackages", { count: 1050 })).toBe("辅助包（1,050）");
  });
});
