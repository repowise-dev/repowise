import { describe, it, expect } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { SymbolDetailBody } from "../../src/symbols/symbol-detail-body.js";

describe("SymbolDetailBody", () => {
  it("labels the blame count as commits in current code and says what it counts", async () => {
    render(
      <SymbolDetailBody
        data={{
          identity: { name: "run", kind: "function", file_path: "src/app.py", start_line: 3 },
          blame_mod_count: 4,
          blame_recent_mod_count: 1,
        }}
      />,
    );

    expect(screen.queryByText("Modifications")).toBeNull();
    const label = screen.getByText("Commits in current code");
    expect(label.closest("div")?.parentElement?.textContent).toContain("4");
    fireEvent.focus(screen.getByRole("button", { name: "What Commits in current code means" }));
    expect((await screen.findByRole("tooltip")).textContent).toMatch(/current lines, by git blame/);
  });
});
