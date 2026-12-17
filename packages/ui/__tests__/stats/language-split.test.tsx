import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LanguageSplit } from "../../src/stats/language-split.js";

describe("LanguageSplit", () => {
  it("excludes languages under 1% from the legend while keeping them in the bar", () => {
    const { container } = render(
      <LanguageSplit
        languages={[
          { language: "python", file_count: 984 },
          { language: "typescript", file_count: 10 },
          { language: "dockerfile", file_count: 6 },
        ]}
      />,
    );

    expect(screen.getByText("Python 98%")).toBeInTheDocument();
    expect(screen.getByText("TypeScript 1%")).toBeInTheDocument();
    expect(screen.queryByText(/Dockerfile/)).not.toBeInTheDocument();

    const bar = screen.getByRole("img");
    expect(bar).toHaveAttribute(
      "aria-label",
      "Python 98%, TypeScript 1%, Dockerfile under 1%",
    );
    expect(container.querySelectorAll('[role="img"] > div')).toHaveLength(3);
  });
});
