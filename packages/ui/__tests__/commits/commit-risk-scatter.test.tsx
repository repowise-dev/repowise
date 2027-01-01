import { render, screen } from "@testing-library/react";
import type { Commit } from "@repowise-dev/types/git";
import { expect, it } from "vitest";
import { CommitRiskScatter } from "../../src/commits/commit-risk-scatter.js";

it("keeps the label of the last tick inside the chart", () => {
  const commit = { sha: "a", lines_added: 9_999, lines_deleted: 0, entropy: 1, files_changed: 3, subject: "Big" } as unknown as Commit;
  render(<CommitRiskScatter commits={[commit]} />);
  expect(screen.getByText("10,000")).toHaveAttribute("text-anchor", "end");
  expect(screen.getByText("1,000")).toHaveAttribute("text-anchor", "middle");
});
