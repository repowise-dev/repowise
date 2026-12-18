import { describe, expect, it } from "vitest";
import type { DeadCodeSummary } from "@repowise-dev/types/dead-code";
import { notJudgedLanguages, nothingJudged } from "./dead-code-lede";

const BASE: DeadCodeSummary = {
  total_findings: 0,
  confidence_summary: {},
  deletable_lines: 0,
  total_lines: 0,
  by_kind: {},
};

describe("not-judged coverage", () => {
  it("is unresolved only when every production language is one no pass judges", () => {
    const cobol = { ...BASE, judged_languages: [], not_judged: { cobol: 118 } };
    expect(nothingJudged(cobol)).toBe(true);
    expect(notJudgedLanguages(cobol)).toBe("COBOL (118 files)");
    expect(nothingJudged({ ...cobol, judged_languages: ["java"] })).toBe(false);
    // An older host reports neither field: its zero keeps reading as before.
    expect(nothingJudged(BASE)).toBe(false);
    expect(notJudgedLanguages(BASE)).toBeNull();
    expect(notJudgedLanguages({ ...BASE, not_judged: { cobol: 1 } })).toBe("COBOL (1 file)");
  });
});
