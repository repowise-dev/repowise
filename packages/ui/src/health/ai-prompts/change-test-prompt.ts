import { bulletList } from "./shared";
import { changeLine, diffCommand, type BlastPromptChange } from "./blast-radius-prompt";
import { formatNumber } from "../../lib/format";
import { count } from "../../blast-radius/review-status";
import type { ReviewTests } from "../../blast-radius/review-tests";

// ─────────────────────────────────────────────────────────────────────
// Test prompt: hand an agent the tests one change needs, in order
// ─────────────────────────────────────────────────────────────────────

export interface ChangeTestPromptInput {
  change: BlastPromptChange;
  /** The analyzed paths, full. */
  changedFiles: string[];
  /** Every path the change touches, when the analysis was capped. */
  changedTotal: number;
  /** How many of `changedFiles` are tests. */
  changedTests: number;
  /** The page's test facts, so the prompt says what the screen says. */
  tests: ReviewTests;
  /** Source files that import the change, and how far away the last one is. */
  reach: { files: number; direct: number; maxHop: number };
  /** Changed files the index has not read yet. */
  newFiles: string[];
}

const NAMED_FILES = 6;
const LISTED_TESTS = 40;

const fence = (commands: string[]) => ["```", ...commands, "```"];

/** Paths one per line, the ones past the cap counted. */
function paths(files: string[], cap = LISTED_TESTS): string[] {
  const rest = files.length - cap;
  return [...files.slice(0, cap).map((p) => `- \`${p}\``), ...(rest > 0 ? [`- and ${formatNumber(rest)} more`] : [])];
}

function changeSection(i: ChangeTestPromptInput): string[] {
  const out = [changeLine(i.change), `Diff: \`${diffCommand(i.change, i.changedFiles)}\``];
  if (i.changedTotal <= NAMED_FILES) return [...out, `Files: ${i.changedFiles.map((p) => `\`${p}\``).join(", ")}`];
  const source = i.changedTotal - i.changedTests;
  return [...out, `${formatNumber(i.changedTotal)} files: ${formatNumber(source)} source or docs, ${count(i.changedTests, "test")}. Read them from the diff.`];
}

/** The first step: the tests closest to the change, by command where one is known. */
function closestStep({ closest }: ReviewTests): string[] {
  if (closest.files.length === 0) return [];
  const out = [`${count(closest.files.length, "test file")}: ${closest.what}.`];
  if (closest.commands.length > 0) out.push(...fence(closest.commands));
  if (closest.withoutCommand.length > 0)
    out.push(
      closest.commands.length > 0 ? "No command is known here for these:" : "No command is known here for them, so take the runner from the project scripts:",
      ...paths(closest.withoutCommand),
    );
  return out;
}

/** The step after the closest tests: the rest of the list, or the whole suite. */
function restStep(t: ReviewTests): string[] {
  if (t.state === "none")
    return ["No test is known to reach this change. Look for the tests that cover the changed files by name and by folder, and run those."];
  if (t.state === "all" || t.state === "behind")
    return [
      `${t.state === "all" ? "The whole suite" : "The whole suite, or as much of it as you can"}. No single command for it is known here: take it from the CI config or the project scripts.`,
    ];
  const first = t.closest.files.length;
  const rest = t.total - first;
  if (rest <= 0) return [];
  const head = `${first > 0 ? "The other " : ""}${count(rest, t.unit)}`;
  if (t.commands.length > 0) {
    const run = t.commands.length === 1 ? "This command runs" : `These ${t.commands.length} commands run`;
    const what = t.commanded > 0 && t.commanded < t.total ? `${formatNumber(t.commanded)} of the ${formatNumber(t.total)}` : "the whole list";
    return [`${head}. ${run} ${what}${first > 0 ? ", step 1 included" : ""}:`, ...fence(t.commands)];
  }
  const done = new Set(t.closest.files);
  const listed = t.list.map((x) => x.path).filter((p) => !done.has(p));
  const unlisted = rest - listed.length;
  return [
    `${head}. No command is known here, so take the runner from the project scripts:`,
    ...paths(listed),
    ...(unlisted > 0 ? [`- and ${formatNumber(unlisted)} that the index counted and did not name`] : []),
  ];
}

function numbered(steps: string[][]): string[] {
  return steps.filter((s) => s.length > 0).flatMap((s, i) => [`${i + 1}. ${s[0]}`, ...s.slice(1)]);
}

function whySection(i: ChangeTestPromptInput): (string | null)[] {
  const { files, direct, maxHop } = i.reach;
  const n = i.newFiles.length;
  return [
    i.tests.why,
    files > 0
      ? `${count(files, "source file")} ${files === 1 ? "imports" : "import"} the changed files within ${count(maxHop, "step")}, ${formatNumber(direct)} directly.`
      : null,
    i.tests.state === "behind" ? "`repowise update` refreshes the index and gives a shorter list." : null,
    `The list comes from the code graph${i.tests.measured ? " and measured coverage" : ", not from measured coverage"}, so it can miss a test.`,
    n > 0
      ? `${count(n, "changed file")} ${n === 1 ? "is" : "are"} newer than the index, so what ${n === 1 ? "it reaches" : "they reach"} is not known:`
      : null,
    ...paths(i.newFiles),
  ];
}

/** The prompt behind "Copy test prompt": run the closest tests, then the rest, and fix what the change broke. */
export function buildChangeTestPrompt(i: ChangeTestPromptInput): string {
  const lines: (string | null)[] = [
    "Test this change and fix what it broke.",
    "",
    "## The change",
    ...changeSection(i),
    "",
    "## Run, in this order",
    ...numbered([closestStep(i.tests), restStep(i.tests)]),
    "",
    "## Why these",
    ...whySection(i),
    "",
    "## Rules",
    bulletList([
      "When a test fails, find out if this change caused it. If it did, fix the cause. If it failed before the change too, say so and leave it.",
      "Do not weaken, skip or delete a test to make it pass.",
      "If the diff changes behaviour that no test checks, add a test that fails without the change.",
    ]),
    "",
    "## Report",
    "What ran, what failed, what you fixed, which tests you added, and what could not run and why.",
  ];
  return lines.filter((l) => l !== null).join("\n");
}
