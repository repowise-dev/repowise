import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import type { ModuleHealthDetail } from "@repowise-dev/types/modules";
import { ModuleHealthDetailView } from "../../src/modules/module-health-detail";

function view(overrides: Partial<ModuleHealthDetail> = {}) {
  const module = {
    module_path: "src/app",
    health_score: 72,
    file_count: 1,
    owners: [],
    top_hotspots: [],
    governing_decisions: [],
    contributor_count: 1,
    ...overrides,
  } as unknown as ModuleHealthDetail;
  return render(<ModuleHealthDetailView module={module} />);
}

describe("ModuleHealthDetailView", () => {
  it("scores the module out of 10", () => {
    view();
    expect(screen.getByText("7.2")).toBeInTheDocument();
    expect(screen.getByText("out of 10")).toBeInTheDocument();
  });

  it("counts one contributor in the singular", () => {
    const { container } = view();
    expect(container.textContent).not.toMatch(/\b1 (contributors|files)\b/);
  });

  it("folds a long list at five", () => {
    view({ top_hotspots: Array.from({ length: 8 }, (_, i) => `src/app/f${i}.py`) });
    expect(screen.getAllByRole("listitem")).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Show all 8" })).toBeInTheDocument();
  });
});
