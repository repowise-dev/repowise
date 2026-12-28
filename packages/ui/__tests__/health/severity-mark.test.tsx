import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SeverityMark } from "../../src/health/severity-mark";

describe("SeverityMark", () => {
  it("marks critical and high with a dot, and leaves medium and low as plain words", () => {
    const dots = (["critical", "high", "medium", "low"] as const).map((severity) => {
      const { container, unmount } = render(<SeverityMark severity={severity} />);
      const dot = container.querySelector("[aria-hidden]") !== null;
      unmount();
      return dot;
    });
    expect(dots).toEqual([true, true, false, false]);
  });

  it("keeps the word in compact form where no dot can stand for it", () => {
    render(<SeverityMark severity="high" compact />);
    expect(screen.getByText("High")).toHaveClass("sr-only");
    render(<SeverityMark severity="low" compact />);
    expect(screen.getByText("Low")).not.toHaveClass("sr-only");
  });
});
