import { describe, it, expect } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { FoldedList } from "../../src/shared/folded-list";

const rows = (n: number) => Array.from({ length: n }, (_, i) => <li key={i}>row {i}</li>);

describe("FoldedList", () => {
  it("folds past the limit and opens to every row", () => {
    render(<FoldedList limit={3}>{rows(5)}</FoldedList>);
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    const toggle = screen.getByRole("button", { name: "Show all 5" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(screen.getAllByRole("listitem")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
  });

  it("shows a short list whole, with no control", () => {
    render(<FoldedList limit={3}>{rows(3)}</FoldedList>);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("never promises all when the server sent only part", () => {
    render(
      <FoldedList limit={3} total={40}>
        {rows(5)}
      </FoldedList>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Show 5 of 40" }));
    expect(screen.getByText("5 of 40 listed")).toBeInTheDocument();
  });
});
