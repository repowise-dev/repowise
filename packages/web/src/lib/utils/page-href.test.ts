import { describe, expect, it } from "vitest";
import { isDocumentSectionId, pageHref } from "./page-href";

describe("pageHref", () => {
  it("opens a file page on its file entity page", () => {
    expect(pageHref("r1", "file_page:src/app.py")).toBe("/repos/r1/files/src/app.py");
  });

  it("opens a document section on its document's file page, at the heading", () => {
    expect(pageHref("r1", "document_section:docs/payments.md#refunds")).toBe(
      "/repos/r1/files/docs/payments.md#refunds",
    );
  });

  it("splits a section id on its last #, so a # in the path survives", () => {
    expect(pageHref("r1", "document_section:docs/c#/guide.md#setup")).toBe(
      `/repos/r1/files/docs/${encodeURIComponent("c#")}/guide.md#setup`,
    );
  });

  it("opens other pages in the docs reader", () => {
    expect(pageHref("r1", "module_page:src")).toBe(
      `/repos/r1/docs?page=${encodeURIComponent("module_page:src")}`,
    );
  });

  it("tells a section id from other page ids", () => {
    expect(isDocumentSectionId("document_section:a.md#b")).toBe(true);
    expect(isDocumentSectionId("file_page:a.md")).toBe(false);
  });
});
