import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Breadcrumb } from "../../src/shared/breadcrumb";

const trail = (n: number) =>
  Array.from({ length: n }, (_, i) => ({ label: `step-${i}`, ...(i % 2 === 0 ? { href: `/${i}` } : {}) }));

describe("Breadcrumb", () => {
  it("prints a step without a page as text, not as a link", () => {
    render(<Breadcrumb segments={trail(4)} />);
    expect(screen.getByRole("link", { name: "step-0" })).toHaveAttribute("href", "/0");
    expect(screen.queryByRole("link", { name: "step-1" })).not.toBeInTheDocument();
    expect(screen.getByText("step-3")).toHaveAttribute("aria-current", "location");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("folds the middle of a long trail on a phone, and opens it on request", () => {
    render(<Breadcrumb segments={trail(7)} />);
    const hidden = (name: string) => screen.getByText(name).closest(".max-sm\\:hidden") !== null;
    expect(["step-1", "step-2", "step-3", "step-4"].map(hidden)).toEqual([true, true, true, true]);
    expect(["step-0", "step-5", "step-6"].map(hidden)).toEqual([false, false, false]);

    fireEvent.click(screen.getByRole("button", { name: "Show the whole path" }));
    expect(screen.getByRole("navigation")).toHaveFocus();
    expect(hidden("step-3")).toBe(false);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
