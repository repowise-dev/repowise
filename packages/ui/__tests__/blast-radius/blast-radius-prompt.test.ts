import { describe, expect, it } from "vitest";
import type { BlastRadiusResponse } from "@repowise-dev/types/blast-radius";
import { buildBlastRadiusPrompt, diffCommand, type BlastPromptInput } from "../../src/health/ai-prompts/blast-radius-prompt.js";
import { blastPromptInput } from "../../src/blast-radius/blast-prompt-input.js";
import { readReach } from "../../src/blast-radius/blast-map-model.js";
import { readTests } from "../../src/blast-radius/review-tests.js";
import { makeReview } from "./review-fixture.js";

const NO_BLAST = { test_impact: undefined, test_commands: [] } as unknown as BlastRadiusResponse;

const INPUT: BlastPromptInput = {
  change: { kind: "branch", label: "feat/x", base: "origin/main", head_sha: "a".repeat(40) },
  changedFiles: ["packages/core/src/a.py", "packages/ui/src/b.tsx"],
  reach: { files: 120, modules: 4, direct: 9, band: "moderate" },
  lookFirst: [{ path: "packages/core/src/a.py", changed: true, signals: ["Needs work 5.4", "Hotspot"] }],
  tests: readTests(makeReview(), NO_BLAST, ["tests/test_a.py"]),
  missingPartners: [{ path: "packages/core/src/a_helpers.py", partnerOf: "packages/core/src/a.py" }],
  owners: [{ name: "Ann", email: "ann@example.com", files: 40 }],
};

describe("buildBlastRadiusPrompt", () => {
  it("carries every fact with full paths and the diff command", () => {
    const p = buildBlastRadiusPrompt({ input: INPUT });
    expect(p).toContain("git diff origin/main...feat/x");
    expect(p).toContain("`packages/core/src/a.py` (changed): Needs work 5.4, Hotspot");
    expect(p).toContain("`packages/core/src/a_helpers.py` (with `packages/core/src/a.py`)");
    expect(p).toContain("Ann <ann@example.com>, 40 files");
    expect(p).toContain("120 source files in 4 modules");
    expect(p).toContain("Verdict:");
    expect(p).toContain("Run 2 test files, the rest can be skipped.");
    // Sections are set apart, so the prompt reads as it is shown.
    expect(p).toContain("\n\n## Changed files (2)\n\n");
    expect(p.split("\n").length).toBeLessThan(70);
  });

  it("states the verdict, counts tests apart, gives the closest command, and names the changed files' owners", () => {
    const p = buildBlastRadiusPrompt({
      input: {
        ...INPUT,
        status: "Look first: 1 changed file changes often or has poor health.",
        reach: { ...INPUT.reach, tests: 30 },
        owners: [{ name: "Ann", email: "ann@example.com", files: 1, of: 2 }],
      },
    });
    expect(p).toContain("Screen verdict: Look first: 1 changed file changes often or has poor health.");
    expect(p).toContain("30 test files also import it (tests to run, not reach)");
    expect(p).toContain("Closest: `pytest tests/test_a.py`");
    expect(p).toContain("## Owners of the changed files");
    expect(p).toContain("Ann <ann@example.com>, owns 1 of the 2 changed files");
  });

  it("never lets the test list read as complete", () => {
    expect(buildBlastRadiusPrompt({ input: INPUT })).toContain("so it can miss a test");
  });

  it("names each kind of change and how to read it", () => {
    expect(buildBlastRadiusPrompt({ input: { ...INPUT, change: { kind: "working_tree", label: "wip" } } })).toContain(
      "git diff HEAD && git status --porcelain",
    );
    expect(
      buildBlastRadiusPrompt({ input: { ...INPUT, change: { kind: "commit", label: "abc", sha: "b".repeat(40) } } }),
    ).toContain(`git show ${"b".repeat(40)}`);
  });

  it("points the MCP flavor at repowise tools", () => {
    const p = buildBlastRadiusPrompt({ input: INPUT, flavor: "claude-code-mcp" });
    expect(p).toContain("get_change_risk");
    expect(p).toContain("get_risk(changed_files=[...])");
  });

  it("says plainly when nothing imports the change, and leaves out a module count it does not have", () => {
    const p = (reach: Partial<BlastPromptInput["reach"]>) => buildBlastRadiusPrompt({ input: { ...INPUT, reach: { ...INPUT.reach, ...reach } } });
    expect(p({ files: 0 })).toContain("no unchanged source file in the index imports it");
    expect(p({ modules: null })).toContain("120 source files import it");
  });
});

describe("buildBlastRadiusPrompt with a health check", () => {
  it("adds the check's verdict and findings once one has run", () => {
    const p = buildBlastRadiusPrompt({
      input: {
        ...INPUT,
        healthCheck: {
          revspec: "origin/main...feat/x",
          verdict: "fail",
          findings: [{ group: "introduced", severity: "high", path: "packages/core/src/a.py", line: 12, message: "Deep nesting (introduced, high)" }],
        },
      },
    });
    expect(p).toContain("## Health check: fail (`repowise health check origin/main...feat/x`)");
    expect(p).toContain("introduced high: `packages/core/src/a.py:12` Deep nesting");
    expect(buildBlastRadiusPrompt({ input: INPUT })).not.toContain("## Health check");
  });
});

describe("buildBlastRadiusPrompt for a merge request", () => {
  it("names it in the forge's words and diffs the two commits read", () => {
    const p = buildBlastRadiusPrompt({
      input: {
        ...INPUT,
        change: {
          kind: "change_request",
          label: "!7",
          term: "merge request",
          title: "Tune the core",
          base_sha: "a".repeat(40),
          head_sha: "b".repeat(40),
        },
      },
    });
    expect(p).toContain("Merge request !7: Tune the core");
    expect(p).toContain(`git diff ${"a".repeat(40)}...${"b".repeat(40)}`);
  });
});

describe("the review prompt for a scored change", () => {
  const result: BlastRadiusResponse = {
    structural_impact_score: 1,
    structural_impact_band: "localized",
    structural_impact_scale: {} as BlastRadiusResponse["structural_impact_scale"],
    overall_risk_score: 1,
    overall_risk_score_compatibility: {} as BlastRadiusResponse["overall_risk_score_compatibility"],
    direct_risks: [],
    transitive_affected: [],
    cochange_warnings: [],
    recommended_reviewers: [],
    test_gaps: [],
    test_commands: ["pytest tests/test_blast.py"],
  };
  const status = { tone: "calm", word: "Small change", reason: "1 file changed.", next: "" } as const;
  const prompt = (review: ReturnType<typeof makeReview>) =>
    buildBlastRadiusPrompt({
      input: blastPromptInput(result, readReach(result, ["src/a.py"]), status, ["src/a.py"], undefined, readTests(review, result, ["src/a.py"]), undefined, undefined, review),
    });

  it("carries the rank and the review's tests, not the blast radius's", () => {
    const p = prompt(makeReview());
    expect(p).toContain("Change risk: Larger than 82% of this repo's recent commits, by size and spread. Mostly 400 lines added and 6 files touched.");
    expect(p).toContain("Run 2 test files, the rest can be skipped.");
    expect(p).not.toContain("tests/test_blast.py");
  });

  it("says to run the whole suite in words, never by the server's code", () => {
    const p = prompt(
      makeReview({
        tests: { status: "run_all", run_all: true, reasons: ["selection_covers_most_of_suite: 2801 of 3488 test files."], tests_to_run: [], total: 0 },
        commands: [],
      }),
    );
    expect(p).toContain("Run all tests. The change can reach 2,801 of the 3,488 test files, so a shorter list would save little.");
    expect(p).not.toMatch(/selection_covers/);
  });
});

describe("the diff command", () => {
  it("names every path, quotes the ones a shell would split, and holds no words", () => {
    const files = ["src/my file.py", "src/$x's.py", ...Array.from({ length: 6 }, (_, i) => `src/${i}.py`)];
    const command = diffCommand({ kind: "files", label: "8 files" }, files);
    expect(command).toBe(`git diff HEAD -- "src/my file.py" 'src/$x'\\''s.py' ${files.slice(2).join(" ")}`);
    expect(diffCommand({ kind: "working_tree", label: "wip" }, [])).toBe("git diff HEAD && git status --porcelain");
  });
});
