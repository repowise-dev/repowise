import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("../../src/wiki/mermaid-diagram", () => ({
  MermaidDiagram: ({ securityLevel }: { securityLevel: string }) => (
    <figure data-security={securityLevel} />
  ),
}));

import { FileDocTab } from "../../src/files/file-doc-tab";
import { WikiMarkdown } from "../../src/wiki/wiki-markdown";

describe("FileDocTab", () => {
  const empty = "No documentation page for this file";
  const references = <aside>References</aside>;

  it("renders repository Markdown with literal HTML above references", () => {
    render(
      <FileDocTab
        wikiPage={null}
        docSlot={<WikiMarkdown repositoryFile content={"# Title\n\n<div>x</div>"} />}
        referencesPanel={references}
      />,
    );
    const article = screen.getByRole("article");
    expect(article).toContainElement(screen.getByRole("heading", { name: "Title" }));
    expect(screen.queryByText(empty)).toBeNull();
    expect(screen.getByText("<div>x</div>")).toBeVisible();
    expect(article.querySelector("div")).toBeNull();
    expect(article.nextElementSibling).toBe(screen.getByText("References"));
    expect(screen.queryByRole("heading", { name: "Code this document refers to" })).toBeNull();
  });

  it("links code mentioned in the document before the incoming references", () => {
    render(
      <FileDocTab
        wikiPage={null}
        docSlot="Guide"
        referencesPanel={references}
        symbolHref={(id) => `/symbols/${encodeURIComponent(id)}`}
        documentSymbols={[
          {
            symbol_id: "invoice.py::render",
            name: "render",
            kind: "method",
            file_path: "invoice.py",
            line: 4,
            section: "Invoice",
          },
          {
            symbol_id: "util.py::parse_config",
            name: "parse_config",
            kind: "function",
            file_path: "util.py",
            line: 5,
            section: "Invoice",
          },
        ]}
      />,
    );
    const section = screen.getByRole("heading", {
      name: "Code this document refers to",
    }).parentElement;
    expect(screen.getByRole("article").nextElementSibling).toBe(section);
    expect(section?.nextElementSibling).toBe(screen.getByText("References"));
    expect(screen.getByRole("link", { name: "render" })).toHaveAttribute(
      "href", "/symbols/invoice.py%3A%3Arender",
    );
    expect(screen.getByRole("link", { name: "parse_config" })).toHaveAttribute(
      "href", "/symbols/util.py%3A%3Aparse_config",
    );
  });

  it("preserves plain fences, runs diagrams strict and shows image alt text", () => {
    const content = "~~~\na   b\n~~~\n\n~~~mermaid\ngraph LR\n~~~\n\n![Logo](logo.png)";
    render(<FileDocTab wikiPage={null} docSlot={<WikiMarkdown repositoryFile content={content} />} />);
    const article = screen.getByRole("article");
    expect(article.querySelector("pre code")?.textContent).toBe("a   b\n");
    expect(article.querySelector("figure")?.dataset.security).toBe("strict");
    expect(article.querySelector("img")).toBeNull();
    expect(screen.getByText("Logo")).toBeVisible();
  });

  it("opens repository links in place and external links in a new tab", () => {
    const content = "[guide](../guide.md) [top](#top) [site](https://example.com)\n\n~~~{r}\nx  y\n~~~";
    render(<FileDocTab wikiPage={null} docSlot={<WikiMarkdown repositoryFile content={content} />} />);
    expect(screen.getByRole("link", { name: "guide" })).not.toHaveAttribute("target");
    expect(screen.getByRole("link", { name: "top" })).not.toHaveAttribute("target");
    expect(screen.getByRole("link", { name: "site" })).toHaveAttribute("target", "_blank");
    expect(screen.getByRole("article").querySelector("pre code")?.textContent).toBe("x  y\n");
  });

  it("draws generated pages with loose diagrams, and keeps the lines of a plain fence", () => {
    const content = "~~~mermaid\ngraph LR\n~~~\n\n~~~\nplain\n~~~";
    render(<FileDocTab wikiPage={null} docSlot={<WikiMarkdown content={content} />} />);
    const article = screen.getByRole("article");
    expect(article.querySelector("figure")?.dataset.security).toBe("loose");
    expect(article.querySelector("pre")).toHaveTextContent("plain");
  });

  it("accepts an empty document", () => {
    render(<FileDocTab wikiPage={null} docSlot={<WikiMarkdown repositoryFile content="" />} />);
    expect(screen.getByRole("article")).toBeEmptyDOMElement();
    expect(screen.queryByText(empty)).toBeNull();
  });

  it("keeps the empty state and references without a document", () => {
    render(<FileDocTab wikiPage={null} referencesPanel={references} />);
    expect(screen.getByText(empty)).toBeVisible();
    expect(screen.getByText("References")).toBeVisible();
  });

  it("keeps wiki metadata, notes and references", () => {
    render(
      <FileDocTab
        wikiPage={{
          id: "wiki", title: "Guide", summary: "", content: "Generated",
          freshness_status: "fresh", confidence: 1, human_notes: "Notes",
          pinned: false, updated_at: "2026-01-01T00:00:00Z",
        }}
        docSlot="Generated"
        referencesPanel={references}
      />,
    );
    expect(screen.getByText(/Written/)).toBeVisible();
    expect(screen.getByText("Notes")).toBeVisible();
    expect(screen.getByRole("article")).toHaveTextContent("Generated");
    expect(screen.getByText("References")).toBeVisible();
  });
});
