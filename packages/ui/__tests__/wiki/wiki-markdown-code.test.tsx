import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import { WikiMarkdown } from "../../src/wiki/wiki-markdown.js";

describe("inline code", () => {
  it("offers line breaks inside a long signature without changing its text", () => {
    const signature = "List(int id) -> Task<Result<Item>>";
    const { container } = render(<WikiMarkdown content={`\`${signature}\``} />);
    const code = container.querySelector("code")!;
    expect(code.textContent).toBe(signature);
    expect(code.querySelectorAll("wbr").length).toBeGreaterThan(2);
    // The arrow is one piece: it must not end a line as "-" and start the next as ">".
    expect(code.querySelector("span")?.textContent).toBe("->");
  });
});
