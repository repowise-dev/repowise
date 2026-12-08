import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { PeriodHealthSummaryResponse } from "@repowise-dev/types/history";
import { PeriodHealthHeadline } from "../../src/commits/period-health-headline.js";

describe("PeriodHealthHeadline", () => {
  it("words improved findings as resolved or improved in the good headline", () => {
    const summary = {
      total: 2,
      improved: 2,
      mixed: 0,
      worsened: 0,
      neutral: 0,
      unscanned: 0,
      findings_resolved: 0,
      findings_improved: 2,
      findings_introduced: 0,
      findings_worsened: 0,
      net_findings: 0,
    } as PeriodHealthSummaryResponse;
    render(<PeriodHealthHeadline summary={summary} period="Past week" />);
    expect(
      screen.getByText("Nothing made health worse. 2 commits made it better, resolving or improving 2 findings."),
    ).toBeInTheDocument();
  });
});
