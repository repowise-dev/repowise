import { createElement } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { BlastRadiusResponse } from "@repowise-dev/types/blast-radius";
import { makeReview } from "../../__tests__/blast-radius/review-fixture";
import { buildChangeTestPrompt, type ChangeTestPromptInput } from "../health/ai-prompts/change-test-prompt";
import { narrowCommands, readTests, reasonWords } from "./review-tests";
import { TestsSection } from "./tests-section";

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

const promptInput = (tests: ChangeTestPromptInput["tests"]): ChangeTestPromptInput => ({
  change: { kind: "commit", label: "abc", sha: "b".repeat(40), title: "Fix it" },
  changedFiles: ["src/a.py"],
  changedTotal: 1,
  changedTests: 0,
  tests,
  reach: { files: 134, direct: 2, maxHop: 3 },
  newFiles: [],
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
    expect(readTests(undefined, blast([]), []).why).toBe("No test in the index reaches them.");
    // Without coverage an empty list proves nothing, and the line says so.
    expect(readTests(undefined, NONE, []).why).toMatch(/does not mean none are needed/);
  });

  it("no selection: the tests the blast radius found, said as linked, never as importing", () => {
    expect(readTests(null, blast(["tests/test_a.py"]), [])).toMatchObject({
      state: "inferred",
      head: "Run 1 test.",
      why: "The index links them to these files through imports, calls or shared fixtures. No coverage data confirms that they run them.",
    });
  });
});

describe("single tests beside test files", () => {
  const ids = ["tests/a.py::t1", "tests/a.py::t2", "tests/a.py::t3"];
  const review = makeReview({
    tests: { tests_to_run: ids, tests_to_run_kind: "test_id", total: 3, summary: "3 test(s) to run for this change (1 of 40 test files)" },
    commands: [`pytest ${ids.join(" ")}`],
  });

  it("sets files, never single tests, against the suite", () => {
    expect(readTests(review, NONE, [])).toMatchObject({
      figure: "1",
      figureNote: "of 40 test files",
      head: "Run 3 tests in 1 file, the rest can be skipped.",
      listNote: "39 of the 40 test files are not needed.",
      commanded: 3,
    });
  });

  it("keeps every named test of a file in its command", () => {
    expect(narrowCommands([`pytest ${ids.join(" ")} tests/b.py`], ["tests/a.py"]).commands).toEqual([`pytest ${ids.join(" ")}`]);
  });

  it("claims no files when some tests are counted apart and not named", () => {
    const apart = makeReview({ tests: { ...review.tests, broadcast_total: 2 }, commands: [] });
    expect(readTests(apart, NONE, [])).toMatchObject({ figure: "5", figureNote: "tests", listNote: "The 3 most likely to fail are listed first." });
  });

  it("lists each test of the blast radius once, by its own name", () => {
    const result = blast(["tests/a.py", "tests/a.py"]);
    result.test_impact!.recommendations.forEach((r, i) => (r.test_id = `tests/a.py::t${i}`));
    const t = readTests(null, result, []);
    expect(t.list.map((x) => x.path)).toEqual(["tests/a.py::t0", "tests/a.py::t1"]);
    expect(t.closest.files).toEqual(["tests/a.py"]);
  });
});

describe("commands", () => {
  it("gives no number for a command that runs whole packages, and does not say none is known", () => {
    const go = makeReview({ tests: { tests_to_run: ["pkg/a_test.go", "pkg/b_test.go"] }, commands: ["go test ./pkg"] });
    const t = readTests(go, NONE, ["pkg/a_test.go"]);
    expect(t).toMatchObject({ packages: ["go test ./pkg"], commanded: 0 });
    expect(t.closest).toMatchObject({ files: ["pkg/a_test.go"], commands: [], packages: ["go test ./pkg"] });
    render(createElement(TestsSection, { tests: t }));
    fireEvent.click(screen.getByRole("button", { name: "Show tests" }));
    expect(screen.getByText("Runs whole packages, so more than the tests listed.")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/No command is known|Runs \d/);
  });

  it("opens for reasons the server counted and did not send", () => {
    const review = makeReview({ tests: { status: "run_all", run_all: true, reasons: ["conftest.py changed"], reasons_total: 3, tests_to_run: [], total: 0 }, commands: [] });
    render(createElement(TestsSection, { tests: readTests(review, NONE, []) }));
    expect(screen.getByRole("button", { name: "Show tests" })).toBeTruthy();
  });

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
    ...promptInput(readTests(runAll, blast(["tests/test_a.py"], ["pytest tests/test_a.py"]), ["src/a.py"])),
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
    expect(p).toContain("2. The other 1 test file.\nThis command runs 1 of them:\n```\npytest tests/test_b.py\n```");
  });

  it("never repeats in step 2 a file step 1 runs, for single tests too", () => {
    const ids = ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t1"];
    const review = makeReview({ tests: { tests_to_run: ids, tests_to_run_kind: "test_id", total: 3 }, commands: [`pytest ${ids.join(" ")}`] });
    const p = buildChangeTestPrompt(input({ tests: readTests(review, NONE, ["tests/a.py"]) }));
    expect(p).toContain("```\npytest tests/a.py::t1 tests/a.py::t2\n```\n2. The other 1 test.\nThis command runs 1 of them:\n```\npytest tests/b.py::t1\n```");
  });

  it("hands on a package command as one, and never says none is known", () => {
    const go = makeReview({ tests: { tests_to_run: ["pkg/a_test.go", "pkg/b_test.go"] }, commands: ["go test ./pkg"] });
    const p = buildChangeTestPrompt(input({ tests: readTests(go, NONE, ["pkg/a_test.go"]) }));
    expect(p).toContain("This command runs a whole package, so more than the tests named here:\n```\ngo test ./pkg\n```");
    expect(p.match(/go test/g)).toHaveLength(1);
    expect(p).not.toContain("No command is known");
  });

  it("index behind: the list's commands, then the whole suite, as the page says", () => {
    const review = makeReview({ tests: { status: "degraded", total: 2, reasons: ["The index predates 24 changed file(s)"], summary: "2 of 3 test files" } });
    const t = readTests(review, NONE, ["tests/test_a.py"]);
    const p = buildChangeTestPrompt(input({ tests: t }));
    expect(p).toMatch(/2\. The other 1 test file\.[^]*pytest tests\/test_b\.py[^]*3\. The whole suite, to be sure/);
    expect(t.hint).toMatch(/^Run the whole suite to be sure/);
  });

  it("does not guess what the files past the cap are", () => {
    const p = buildChangeTestPrompt(input({ changedTotal: 300, changedTests: 0, changedFiles: ["src/a.py", "src/b.py"] }));
    expect(p).toContain("300 files. The first 2: 2 source or docs, 0 tests. Read them from the diff.");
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

describe("a command that names single tests", () => {
  const review = makeReview({ tests: { tests_to_run: ["tests/a.py::one"], tests_to_run_kind: "test_id", total: 1 }, commands: ["pytest tests/a.py::one"] });
  const two = blast(["tests/a.py::two"], ["pytest tests/a.py::two"]);
  two.test_impact!.recommendations[0]!.test_file = "tests/a.py";

  it("covers only those tests, so another test of the file keeps its own command", () => {
    expect(narrowCommands(["pytest tests/a.py::one"], ["tests/a.py::one", "tests/a.py::two"])).toEqual({
      commands: ["pytest tests/a.py::one"],
      missing: ["tests/a.py::two"],
    });
    expect(narrowCommands(["pytest tests/a.py::one"], ["tests/a.py"]).missing).toEqual(["tests/a.py"]);
    const t = readTests(review, two, ["src/a.py"]);
    const prompt = buildChangeTestPrompt(promptInput(t));
    expect(prompt).toContain("tests/a.py::one");
    expect(prompt).toContain("tests/a.py::two");
  });
});

describe("tests the evidence is old for", () => {
  function measured(reason: string): BlastRadiusResponse {
    const r = blast(["tests/gone.py"], ["pytest tests/gone.py"]);
    Object.assign(r.test_impact!.recommendations[0]!, { basis: "measured", stale: true, stale_reason: reason });
    r.test_impact!.recommendations_by_primary_basis = { measured: 1, inferred: 0 };
    return r;
  }

  it("never names a test file that no longer exists", () => {
    const t = readTests(null, measured("test_file_missing"), ["src/a.py"]);
    expect(t).toMatchObject({ total: 0, commands: [], list: [], measured: false });
    expect(JSON.stringify(t)).not.toContain("gone.py");
    expect(JSON.stringify(readTests(makeReview(), measured("test_file_missing"), ["src/a.py"]))).not.toContain("gone.py");
  });

  it("says when the test changed after its coverage was measured, on the page and in the prompt", () => {
    const t = readTests(null, measured("test_file_changed"), ["src/a.py"]);
    expect(t.why).toBe("Coverage shows that they run these files. 1 test changed after that coverage was measured, so for it it may be out of date.");
    expect(t.list[0]!.why).toBe("ran the changed code before this test changed");
    expect(buildChangeTestPrompt(promptInput(t))).toContain("changed after that coverage was measured");
  });
});

it("says how the tests left apart are tied to the change: by a conftest.py, or through other files", () => {
  const why = (tests: object) => readTests(makeReview({ tests }), NONE, []).why;
  expect(why({ broadcast_total: 12, import_closure_total: 0 })).toContain("12 run under a conftest.py that reaches it.");
  expect(why({ broadcast_total: 12, import_closure_total: 0 })).not.toContain("import");
  expect(why({ broadcast_total: 0, import_closure_total: 1 })).toContain("1 imports it only through other files.");
});
