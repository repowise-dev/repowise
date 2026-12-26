import { describe, expect, it } from "vitest";
import type { BlastRadiusResponse } from "@repowise-dev/types/blast-radius";
import { makeReview } from "../../__tests__/blast-radius/review-fixture";
import { buildChangeTestPrompt, type ChangeTestPromptInput } from "../health/ai-prompts/change-test-prompt";
import { narrowCommands, readTests, reasonWords } from "./review-tests";

const NONE = { test_commands: [] } as unknown as BlastRadiusResponse;
const COVERS = "selection_covers_most_of_suite: 2801 of 3488 test files.";

function blast(files: string[], commands: string[] = []): BlastRadiusResponse {
  return {
    test_commands: commands,
    test_impact: {
      recommendations: files.map((f) => ({ test_id: f, test_file: f, basis: "inferred" })),
      recommendations_total: files.length,
      recommendations_by_primary_basis: { measured: 0, inferred: files.length },
      coverage: { status: "available" },
      analysis: { partial: false, stale: false },
    },
  } as unknown as BlastRadiusResponse;
}

const runAll = makeReview({
  tests: {
    status: "run_all",
    run_all: true,
    reasons: [COVERS],
    tests_to_run: ["tests/test_a.py", "tests/test_b.py"],
    total: 2,
    tests_to_run_kind: "test_file",
    why: { "tests/test_a.py": "src/a.py changed (call-graph)", "tests/test_b.py": "runs with every subset: it reads files at run time" },
    always_run_total: 1,
  },
  commands: [],
});

describe("the test line", () => {
  it("whole suite: says so, how many to start with, and why, never by the server's code", () => {
    const t = readTests(runAll, blast(["tests/test_a.py"], ["pytest tests/test_a.py"]), ["src/a.py"]);
    expect(t).toMatchObject({
      state: "all",
      figure: "All",
      figureNote: "3,488 test files",
      head: "Run all tests, 2 files first.",
      why: "The change can reach 2,801 of the 3,488 test files, so a shorter list would save little.",
    });
    expect(t.list.map((x) => x.why)).toEqual(["calls the changed code", "runs with every change"]);
    expect(t.closest).toMatchObject({ files: ["tests/test_a.py"], commands: ["pytest tests/test_a.py"] });
    expect(JSON.stringify(t)).not.toMatch(/selection_/);
  });

  it("whole suite with several reasons: the first in the line, the count of the rest", () => {
    const review = makeReview({
      tests: { status: "run_all", run_all: true, reasons: ["conftest.py changed: every test imports it; 40 test file(s) run for it."], reasons_total: 3, tests_to_run: [], total: 0 },
      commands: [],
    });
    const t = readTests(review, NONE, []);
    expect([t.head, t.why]).toEqual(["Run all tests.", "conftest.py changed. 2 more reasons are under Show tests."]);
    expect(t.reasons).toEqual(["conftest.py changed: every test imports it; 40 test files run for it."]);
    expect(t.moreReasons).toBe(2);
  });

  it("selected: the rest can be skipped, and what the tests are", () => {
    const review = makeReview({
      tests: {
        total: 2,
        always_run_total: 1,
        summary: "2 of 3488 test files",
        why: { "tests/test_a.py": "docs/a.md changed (named-by: tests/test_a.py)", "tests/test_b.py": "runs with every subset: x" },
      },
    });
    const t = readTests(review, NONE, ["docs/a.md"]);
    expect(t).toMatchObject({ state: "selected", figure: "2", figureNote: "of 3,488 test files", head: "Run 2 test files, the rest can be skipped." });
    expect(t.why).toBe("1 of them names the changed files. The other 1 run with every change, because the index cannot tell what they reach.");
    expect(t.closest).toMatchObject({ files: ["tests/test_a.py"], commands: ["pytest tests/test_a.py"] });
    expect(t.listNote).toBe("3,486 of the 3,488 test files are not needed.");
  });

  it("counts the tests the selection keeps apart, and never says none need to run while they do", () => {
    const review = makeReview({ tests: { tests_to_run: [], total: 0, broadcast_total: 2, import_closure_total: 1 }, commands: [] });
    expect(readTests(review, NONE, [])).toMatchObject({ state: "selected", total: 3, head: "Run 3 test files, the rest can be skipped." });
  });

  it("index behind: a list that could not be narrowed, and what to do", () => {
    const review = makeReview({
      tests: { status: "degraded", total: 2842, reasons: ["The index predates 24 changed file(s) outside this change; x."], summary: "2842 of 3488 test files" },
    });
    const t = readTests(review, NONE, ["tests/test_a.py"]);
    expect(t.head).toBe("Run 2,842 of the 3,488 test files, 1 close one first.");
    expect(t.why).toBe("The index is older than 24 files changed outside this change, so the tests could not be narrowed.");
    expect(t.hint).toMatch(/`repowise update`/);
  });

  it("a selection that never ran is run everything, never no tests", () => {
    const review = makeReview({ tests: { status: "timeout", run_all: false, reasons: [], tests_to_run: [], total: 0 }, commands: [] });
    expect(readTests(review, NONE, [])).toMatchObject({ state: "all", head: "Run all tests.", why: "Nothing narrower is known to cover this change." });
  });

  it("none found: only a selection says none need to run", () => {
    expect(readTests(makeReview({ tests: { tests_to_run: [], total: 0 }, commands: [] }), NONE, [])).toMatchObject({
      state: "none",
      figure: "0",
      head: "No test needs to run for this change.",
    });
    expect(readTests(undefined, blast([]), []).why).toBe("No test in the index runs or imports them.");
    // Without coverage an empty list proves nothing, and the line says so.
    expect(readTests(undefined, NONE, []).why).toMatch(/does not mean none are needed/);
  });

  it("no selection: the tests the blast radius found, said as found by imports", () => {
    expect(readTests(null, blast(["tests/test_a.py"]), [])).toMatchObject({
      state: "inferred",
      head: "Run 1 test.",
      why: "They import these files. No coverage data confirms that they run them.",
    });
  });
});

describe("commands", () => {
  it("cuts a known command to the wanted files, in its own form, and names what none runs", () => {
    const commands = ["cd backend && pytest tests/a.py tests/b.py", "npm --prefix packages/ui test -- __tests__/x.test.ts __tests__/y.test.ts", "go test ./..."];
    expect(narrowCommands(commands, ["backend/tests/b.py", "packages/ui/__tests__/x.test.ts", "tests/z.py"])).toEqual({
      commands: ["cd backend && pytest tests/b.py", "npm --prefix packages/ui test -- __tests__/x.test.ts"],
      missing: ["tests/z.py"],
    });
    expect(narrowCommands(["pytest 'tests/a b.py' tests/c.py"], ["tests/a b.py"]).commands).toEqual(["pytest 'tests/a b.py'"]);
  });

  it("says when no command is known rather than making one up", () => {
    const t = readTests(makeReview({ commands: [] }), NONE, ["tests/test_a.py"]);
    expect(t.closest).toMatchObject({ files: ["tests/test_a.py"], commands: [], withoutCommand: ["tests/test_a.py"] });
    expect(t.commanded).toBe(0);
  });
});

it("spells out a reason code it does not know", () => {
  expect(reasonWords("some_new_code: 3 file(s) moved")).toBe("Some new code: 3 files moved.");
});

describe("the test prompt", () => {
  const input = (over: Partial<ChangeTestPromptInput>): ChangeTestPromptInput => ({
    change: { kind: "commit", label: "abc", sha: "b".repeat(40), title: "Fix it" },
    changedFiles: ["src/a.py"],
    changedTotal: 1,
    changedTests: 0,
    tests: readTests(runAll, blast(["tests/test_a.py"], ["pytest tests/test_a.py"]), ["src/a.py"]),
    reach: { files: 134, direct: 2, maxHop: 3 },
    newFiles: [],
    ...over,
  });

  it("gives the change, the closest command, then the suite, with no invented command and no server code", () => {
    const p = buildChangeTestPrompt(input({}));
    expect(p).toContain(`Diff: \`git show ${"b".repeat(40)}\``);
    expect(p).toContain("1. 1 test file: the ones closest to the changed code.\n```\npytest tests/test_a.py\n```");
    expect(p).toContain("2. The whole suite. No single command for it is known here");
    expect(p).toContain("134 source files import the changed files within 3 steps, 2 directly.");
    expect(p).toContain("Do not weaken, skip or delete a test");
    expect(p).not.toMatch(/selection_|undefined|\u2014/);
  });

  it("lists the selection's commands after the closest tests", () => {
    const p = buildChangeTestPrompt(input({ tests: readTests(makeReview(), NONE, ["tests/test_a.py"]) }));
    expect(p).toContain("2. The other 1 test file. This command runs the whole list, step 1 included:\n```\npytest tests/test_a.py tests/test_b.py\n```");
  });

  it("names the tests themselves when no command is known", () => {
    const p = buildChangeTestPrompt(input({ tests: readTests(makeReview({ commands: [] }), NONE, ["tests/test_a.py"]) }));
    expect(p).toContain("- `tests/test_a.py`");
    expect(p).toContain("- `tests/test_b.py`");
    expect(p).toContain("take the runner from the project scripts");
  });

  it("sends the agent looking when no test is known, and names the files the index has not read", () => {
    const p = buildChangeTestPrompt(input({ tests: readTests(undefined, NONE, []), newFiles: ["src/a.py"] }));
    expect(p).toContain("1. No test is known to reach this change.");
    expect(p).toContain("1 changed file is newer than the index, so what it reaches is not known:\n- `src/a.py`");
  });
});
