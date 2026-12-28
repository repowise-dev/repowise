import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { ChangeHealthCheckResponse } from "@repowise-dev/types/blast-radius";
import { HealthCheckPanel, shortRevspec } from "../../src/blast-radius/health-check-panel.js";

const RESULT: ChangeHealthCheckResponse = {
  change_id: "branch:feat/x",
  revspec: "origin/main...feat/x",
  status: "complete",
  explanation: null,
  scope: {},
  skipped: {},
  gate: { passed: false, verdict: "fail", fail_on: "introduced", fail_at: "high", failing_count: 1, warning_count: 1, note_count: 1, notes: [] },
  findings: [
    { source: "health", rule: "deep_nesting", level: "error", file_path: "src/a.py", line_number: 3, symbol: null, message: "Deep nesting (introduced, high)", fingerprint: "1", change_kind: "introduced", severity: "high" },
    { source: "diff-risk", rule: "added-suppression", level: "warning", file_path: "src/b.py", line_number: 9, symbol: null, message: "noqa added", fingerprint: "2" },
    { source: "health", rule: "long_function", level: "note", file_path: "src/c.py", line_number: 1, symbol: null, message: "Long function (resolved, medium)", fingerprint: "3", change_kind: "resolved", severity: "medium" },
  ],
};

describe("HealthCheckPanel", () => {
  it("shows nothing until the check has run, then its progress", () => {
    const { container, rerender } = render(<HealthCheckPanel state={undefined} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<HealthCheckPanel state={{ status: "running" }} />);
    expect(screen.getByText(/Reading both sides/)).toBeInTheDocument();
  });

  it("cuts full shas in the revspec it names", () => {
    expect(shortRevspec(`${"a".repeat(40)}...${"b".repeat(40)}`)).toBe("aaaaaaaa...bbbbbbbb");
    expect(shortRevspec("origin/main...feat/x")).toBe("origin/main...feat/x");
  });

  it("groups findings and names the verdict at the CLI defaults", () => {
    render(<HealthCheckPanel state={{ status: "done", result: RESULT }} />);
    expect(screen.getByText("Fail")).toBeInTheDocument();
    expect(screen.getByText(/Fails on introduced at high/)).toBeInTheDocument();
    expect(screen.getByText(/^Introduced/)).toBeInTheDocument();
    expect(screen.getByText(/^Diff risk/)).toBeInTheDocument();
    expect(screen.getByText(/^Fixed/)).toBeInTheDocument();
    expect(screen.getByText(/added-suppression: noqa added/)).toBeInTheDocument();
  });
});
