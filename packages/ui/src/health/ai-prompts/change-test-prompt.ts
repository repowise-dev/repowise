import { bulletList } from "./shared";
import { changeLine, diffCommand, type BlastPromptChange } from "./blast-radius-prompt";
import { formatNumber } from "../../lib/format";
import { count } from "../../blast-radius/review-status";
import { narrowCommands, type ReviewTests } from "../../blast-radius/review-tests";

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
  const analyzed = i.changedFiles.length;
  const split = `${formatNumber(analyzed - i.changedTests)} source or docs, ${count(i.changedTests, "test")}`;
  // What the files past the cap are is not known.
  const files = i.changedTotal > analyzed ? `${formatNumber(i.changedTotal)} files. The first ${formatNumber(analyzed)}: ${split}` : `${formatNumber(analyzed)} files: ${split}`;
  return [...out, `${files}. Read them from the diff.`];
}

const SCRIPTS = "take the runner from the project scripts";

/** Commands for whole packages: what they cover is not known, so the agent is told. */
function packageLines(commands: string[]): string[] {
  const run = commands.length === 1 ? "This command runs a whole package" : `These ${commands.length} commands run whole packages`;
  return [`${run}, so more than the tests named here:`, ...fence(commands)];
}

/** The first step: the tests closest to the change, by command where one is known. */
function closestStep({ closest }: ReviewTests): string[] {
  const { files, commands, withoutCommand, packages } = closest;
  if (files.length === 0) return [];
  const out = [`${count(files.length, "test file")}: ${closest.what}.`];
  if (commands.length > 0) out.push(...fence(commands));
  if (withoutCommand.length === 0) return out;
  if (packages.length > 0) return [...out, "No command names these:", ...paths(withoutCommand), ...packageLines(packages)];
  out.push(commands.length > 0 ? "No command is known here for these:" : `No command is known here for them, so ${SCRIPTS}:`, ...paths(withoutCommand));
  return out;
}

/** The rest of the list, without the files the first step runs. */
function listStep(t: ReviewTests): string[] {
  const done = new Set(t.closest.files);
  const left = t.list.filter((x) => !done.has(x.file));
  const unlisted = Math.max(0, t.total - t.list.length);
  if (left.length + unlisted === 0) return [];
  const head = `${done.size > 0 ? "The other " : ""}${count(left.length + unlisted, t.unit)}.`;
  const { commands, missing } = narrowCommands(t.commands, left.map((x) => x.file));
  const without = new Set(missing);
  const names = left.filter((x) => without.has(x.file)).map((x) => x.path);
  // Step 1 already gives the package commands when it needs them.
  const packages = t.packages.filter((c) => !t.closest.packages.includes(c));
  const out = [head];
  if (commands.length > 0) out.push(`${commands.length === 1 ? "This command runs" : `These ${commands.length} commands run`} ${formatNumber(left.length - names.length)} of them:`, ...fence(commands));
  if (packages.length > 0) out.push(...packageLines(packages));
  if (names.length > 0) out.push(namesWords(t, commands.length), ...paths(names));
  if (unlisted > 0) out.push(`- and ${formatNumber(unlisted)} that the index counted and did not name`);
  return out;
}

function namesWords(t: ReviewTests, commands: number): string {
  if (t.packages.length > 0) return "No command names these. Run the ones the package commands leave out:";
  return commands > 0 ? "No command is known here for these:" : `No command is known here, so ${SCRIPTS}:`;
}

/** The steps after the closest tests: the rest of the list, then the whole suite where the list is not enough. */
function restSteps(t: ReviewTests): string[][] {
  const noCommand = "No single command for it is known here: take it from the CI config or the project scripts.";
  if (t.state === "none")
    return [["No test is known to reach this change. Look for the tests that cover the changed files by name and by folder, and run those."]];
  if (t.state === "all") return [[`The whole suite. ${noCommand}`]];
  if (t.state === "behind") return [listStep(t), [`The whole suite, to be sure: the index is too old to rule the other tests out. ${noCommand}`]];
  return [listStep(t)];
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
    ...numbered([closestStep(i.tests), ...restSteps(i.tests)]),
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
