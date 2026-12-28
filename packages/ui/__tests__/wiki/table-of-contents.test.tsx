import { afterEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { TableOfContents } from "../../src/wiki/table-of-contents.js";

afterEach(() => {
  document.querySelectorAll("[data-page]").forEach((el) => el.remove());
});

describe("TableOfContents", () => {
  it("lists headings as they read on the page and skips comments in code", () => {
    render(
      <TableOfContents
        content={"## Setup (`README.md`)\n```sh\n# install first\nmake\n```\n```x``` is a flag\n## See [the guide](x.md)\n### Last"}
      />,
    );
    expect(screen.getAllByRole("link").map((a) => a.textContent)).toEqual([
      "Setup (README.md)",
      "See the guide",
      "Last",
    ]);
  });

  it("marks the section being read after a jump, also between repeated headings", () => {
    // Three headings on the page: Examples, API, Examples.
    let scrolled = 0;
    const tops = [0, 2000, 4000];
    ["examples", "api", "examples"].forEach((id, i) => {
      const el = document.createElement("h2");
      el.id = id;
      el.dataset.page = "";
      el.getBoundingClientRect = () => ({ top: tops[i]! - scrolled }) as DOMRect;
      document.body.append(el);
    });
    render(<TableOfContents content={"## Examples\n## API\n## Examples"} />);
    const marked = () =>
      screen.getAllByRole("link").findIndex((a) => a.className.includes("font-medium"));
    expect(marked()).toBe(0);
    for (const [to, index] of [[4500, 2], [2500, 1], [0, 0]] as const) {
      scrolled = to;
      act(() => void fireEvent.scroll(document));
      expect(marked()).toBe(index);
    }
  });

  it("marks the last section at the end of the page", () => {
    const pane = document.createElement("div");
    pane.dataset.page = "";
    ["one", "two"].forEach((id, i) => {
      const el = document.createElement("h2");
      el.id = id;
      // Both stay low on the screen: the page is too short to lift them.
      el.getBoundingClientRect = () => ({ top: 400 + i * 200 }) as DOMRect;
      pane.append(el);
    });
    document.body.append(pane);
    Object.defineProperties(pane, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 900 },
      scrollTop: { value: 400 },
    });
    render(<TableOfContents content={"## One\n## Two"} />);
    act(() => void fireEvent.scroll(pane));
    const two = screen.getByRole("link", { name: "Two" });
    expect(two.className).toContain("font-medium");
    // Scrolling something else, such as the pages tree, leaves the mark alone.
    const tree = document.createElement("div");
    tree.dataset.page = "";
    document.body.append(tree);
    act(() => void fireEvent.scroll(tree));
    expect(two.className).toContain("font-medium");
  });
});
