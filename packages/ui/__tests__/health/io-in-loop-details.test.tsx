import { describe, it, expect } from "vitest";
import { render } from "@testing-library/react";
import { BiomarkerDetails } from "../../src/health/biomarker-details.js";

function text(details: Record<string, unknown>): string | null {
  return render(<BiomarkerDetails biomarkerType="io_in_loop" details={details} />).container
    .textContent;
}

describe("io_in_loop details", () => {
  it("names a cross-function database call per row N+1", () => {
    expect(text({ boundary_kind: "db", cross_function: true })).toContain("cross-function N+1");
  });

  it("never names a batched loop N+1", () => {
    const batched = { boundary_kind: "db", chunked_iteration: true };
    expect(text({ ...batched, cross_function: true })).toContain("cross-function, once per batch");
    expect(text({ ...batched, cross_function: false })).toContain("once per batch");
    expect(text({ ...batched, cross_function: true })).not.toContain("N+1");
  });
});
