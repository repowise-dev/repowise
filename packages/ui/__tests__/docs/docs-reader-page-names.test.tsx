import { beforeAll, describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { DocPage } from "@repowise-dev/types/docs";
import { DocsReader } from "../../src/docs/docs-reader.js";

/** A page named in bold opens, also on a page written before links to names were stored. */

beforeAll(() => {
  Element.prototype.scrollTo = () => {};
});

const page = (id: string, title: string, over: Partial<DocPage> = {}): DocPage =>
  ({ id, title, repository_id: "r1", page_type: id.split(":")[0], content: "", target_path: "", provider_name: "openai", generation_level: 4, version: 1, confidence: 0.8, freshness_status: "fresh", metadata: {}, created_at: "2026-08-01T00:00:00Z", updated_at: "2026-08-01T00:00:00Z", ...over }) as unknown as DocPage;

const others = [
  page("onboarding:start", "Getting Started"),
  page("module_page:a", "Health"),
  page("module_page:b", "Health"),
  page("document_section:p", "Privacy"),
  page("module_page:gone", "Old", { freshness_status: "tombstone" }),
];

/** The links in the text of the page, by name. */
function namesIn(opened: DocPage): (string | null)[][] {
  const { container } = render(
    <DocsReader page={opened} pages={[opened, ...others]} repoId="r1" persona="contributor" sidebarOpen={false} buildPageHref={(id) => `?page=${id}`} LinkComponent={({ href, children, ...rest }) => <a href={href} {...rest}>{children}</a>} />,
  );
  expect(screen.getByText(/anything else/)).toBeInTheDocument();
  return [...container.querySelectorAll("article strong a")].map((a) => [a.textContent, a.getAttribute("href")]);
}

const content = "Read **Getting Started**, **Health**, **Privacy**, **Old**, **Overview** and **anything else**.";

describe("page names in bold", () => {
  it("link to the one page with that title, and never to a guess, a removed page or the page itself", () => {
    expect(namesIn(page("repo_overview:r", "Overview", { content }))).toEqual([["Getting Started", "?page=onboarding:start"]]);
  });

  it("go where the page says when it stores the link", () => {
    const metadata = { wiki_links: [{ anchor: "Health", target_page_id: "module_page:b", kind: "page" }] };
    expect(namesIn(page("repo_overview:r", "Overview", { content, metadata }))).toContainEqual(["Health", "?page=module_page:b"]);
  });

  it("link once in the text of a section, and every time in lists and tables", () => {
    const name = "**Getting Started**";
    const { length } = namesIn(page("repo_overview:r", "Overview", {
      content: `${name} and ${name}, not anything else.\n\n${name} again.\n\n- ${name}\n- ${name}\n\n## Next\n\n${name} and ${name}.\n\n| Part |\n|---|\n| ${name} |`,
    }));
    // One in the text above the heading, two in the list, one in the text below it, one in the table.
    expect(length).toBe(5);
  });

  it("keep every link in a list inside a quote", () => {
    const name = "**Getting Started**";
    const { length } = namesIn(page("repo_overview:r", "Overview", { content: `> ${name}, not anything else, and ${name}.\n>\n> - ${name}\n> - ${name}` }));
    expect(length).toBe(3);
  });

  it("go to the wiki's page when a document section has the same title", () => {
    const section = page("document_section:s", "Getting Started");
    const opened = page("repo_overview:r", "Overview", { content });
    const { container } = render(
      <DocsReader page={opened} pages={[opened, section, ...others]} repoId="r1" persona="contributor" sidebarOpen={false} buildPageHref={(id) => `?page=${id}`} LinkComponent={({ href, children, ...rest }) => <a href={href} {...rest}>{children}</a>} />,
    );
    expect(container.querySelector("article strong a")?.getAttribute("href")).toBe("?page=onboarding:start");
  });

  it("are not a link inside a link", () => {
    expect(namesIn(page("repo_overview:r", "Overview", { content: "Not anything else: [**Getting Started**](https://example.com)." }))).toEqual([]);
  });

  it("stay plain in the repository's own documents", () => {
    expect(namesIn(page("document_section:d", "Readme", { content }))).toEqual([]);
  });
});
