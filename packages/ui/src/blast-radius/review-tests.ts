/**
 * What the page says about tests, read once from the change's selection, or
 * from the blast radius when there is none (picked files, or a server that
 * could not score the change). Pure: the line, the list and the prompt all
 * read this, so they never disagree.
 *
 * A selection that did not run is "run everything", never "no tests".
 */

import type { BlastRadiusResponse, ChangeReview, ChangeTestsBlock } from "@repowise-dev/types/blast-radius";
import { formatNumber } from "../lib/format";
import { count } from "./review-status";

/**
 * - `all`: the whole suite, nothing narrower is worth it or known
 * - `behind`: a list, but the index was too old to narrow it
 * - `selected`: a list, the rest can be skipped
 * - `inferred`: tests the blast radius found, with no selection behind them
 * - `none`: no test is known for the change
 */
export type TestsState = "all" | "behind" | "selected" | "inferred" | "none";

export interface ListedTest {
  /** What the list names: a test file, or one test in it (`tests/a.py::test_x`). */
  path: string;
  /** The file it is in. */
  file: string;
  /** Why it is in the list, in words; null when the server did not say. */
  why: string | null;
}

/** The few tests to run first, and the part of a known command that runs them. */
export interface ClosestTests {
  files: string[];
  /** What to run in them: a file whole, or the single tests known in it. */
  tests: string[];
  /** What they are: "the tests changed here". */
  what: string;
  commands: string[];
  /** Tests among them no known command names. */
  withoutCommand: string[];
  /** For those: the commands that run whole packages, and may run them too. */
  packages: string[];
}

export interface ReviewTests {
  state: TestsState;
  /** The figure above the fold and the words under it. */
  figure: string;
  figureNote: string;
  /** The one line: what to run, then why. */
  head: string;
  why: string;
  /** What to do about it, with a command in backticks. */
  hint: string | null;
  total: number;
  unit: "test" | "test file";
  measured: boolean;
  /** Every reason the whole suite runs, in words; more than one when several rules said so. */
  reasons: string[];
  /** Reasons the server counted and did not send. */
  moreReasons: number;
  closest: ClosestTests;
  /** Commands for the listed tests; empty when none is known. */
  commands: string[];
  /** The ones among them that name no listed file: they run whole packages, so what they cover is not counted. */
  packages: string[];
  /** Listed tests the other commands name. */
  commanded: number;
  list: ListedTest[];
  /** What the list leaves out or puts first. */
  listNote: string | null;
}

/** Statuses where a selection was made; any other is a selection that did not run. */
const SELECTED = new Set(["selected", "degraded", "run_all"]);
/** More direct tests than this are no longer "the closest ones". */
const CLOSEST_MAX = 10;

const fileOf = (test: string) => test.split("::", 1)[0]!;

/** The server's reason words for one listed test, by the evidence that put it there. */
const WHY: Record<string, string> = {
  "changed-test": "changed here",
  coverage: "runs the changed code",
  "call-graph": "calls the changed code",
  "import-graph": "imports the changed code",
  "conftest-fixture": "uses a fixture that reaches the change",
  "named-by": "names a changed file",
  "filename-pattern": "is named for a changed file",
  "package-init": "loads a package that holds the change",
};

function evidenceOf(why: string | undefined): string | null {
  return why?.match(/ changed \(([\w-]+)/)?.[1] ?? null;
}

const runsAlways = (why: string | undefined) => Boolean(why?.startsWith("runs with every subset"));

function whyWords(path: string, why: string | undefined, changed: ReadonlySet<string>): string | null {
  if (changed.has(path)) return WHY["changed-test"]!;
  if (runsAlways(why)) return "runs with every change";
  if (why?.includes("changed after the index was built")) return "reaches a file newer than the index";
  return WHY[evidenceOf(why) ?? ""] ?? null;
}

/** `(held, suite)` from the server's "2801 of 3488 test files", the only place it says how big the suite is. */
function suiteShare(t: ChangeTestsBlock): { held: number; suite: number } | null {
  const m = [t.summary, ...t.reasons].join(" ").match(/(\d+) of (\d+) test files/);
  return m ? { held: Number(m[1]), suite: Number(m[2]) } : null;
}

/** A server reason as a sentence: no code words, no `file(s)`. */
export function reasonWords(reason: string): string {
  const share = reason.match(/^selection_covers_most_of_suite: (\d+) of (\d+) test files/);
  if (share)
    return `The change can reach ${formatNumber(Number(share[1]))} of the ${formatNumber(Number(share[2]))} test files, so a shorter list would save little.`;
  const plain = reason
    // Any other code a server leads with is spelled out rather than shown raw.
    .replace(/^[a-z]+(?:_[a-z]+)+(?=[:.]|$)/, (code) => code.charAt(0).toUpperCase() + code.slice(1).replaceAll("_", " "))
    .replace(/\b(\d+)( [\w ]*?)(file|test|path)\(s\)/g, (_, n: string, between: string, noun: string) => `${n}${between}${noun}${n === "1" ? "" : "s"}`)
    .trim();
  return /[.!?]$/.test(plain) ? plain : `${plain}.`;
}

/** A reason cut to what happened: the text before its first colon ("docs/CHANGELOG.md changed"). */
function reasonHead(reason: string): string {
  const cut = reason.indexOf(": ");
  return cut > 0 && !reason.startsWith("selection_") ? `${reason.slice(0, cut)}.` : reasonWords(reason);
}

/** The runner a command starts with, up to where its test arguments begin, and the folder they are read from. */
function splitCommand(command: string): { head: string; args: string[]; folder: string } | null {
  const tokens = command.match(/"[^"]*"|'[^']*'|\S+/g) ?? [];
  const at = tokens.findIndex((t) => t === "--" || t === "pytest");
  if (at < 0) return null;
  const folder = command.match(/^cd ("[^"]*"|'[^']*'|\S+) && /)?.[1] ?? command.match(/ --prefix ("[^"]*"|'[^']*'|\S+)/)?.[1] ?? "";
  return { head: tokens.slice(0, at + 1).join(" "), args: tokens.slice(at + 1), folder: unquote(folder) };
}

const unquote = (token: string) => token.replace(/^["']|["']$/g, "");

/** A command's arguments as tests, from the repository root: a file, or one test in it. */
function testArgs(command: string): { head: string; args: { arg: string; test: string }[] } {
  const parts = splitCommand(command);
  if (!parts) return { head: command, args: [] };
  const from = parts.folder ? `${parts.folder}/` : "";
  return { head: parts.head, args: parts.args.map((arg) => ({ arg, test: `${from}${unquote(arg)}` })) };
}

/**
 * *commands* cut to the arguments that run *tests*, and the tests none of them
 * runs whole. A file runs every test in it; a single test runs only itself.
 */
export function narrowCommands(commands: string[], tests: string[]): { commands: string[]; missing: string[] } {
  const files = new Set(tests.map(fileOf));
  const left = new Set(tests);
  const ran = new Set<string>();
  const cut: string[] = [];
  for (const command of commands) {
    const { head, args } = testArgs(command);
    const kept = args.filter(({ test }) => {
      const file = fileOf(test);
      if (ran.has(file) || ran.has(test)) return false;
      const hits = test === file ? files.has(file) : left.has(test) || left.has(file);
      if (!hits) return false;
      ran.add(test);
      return true;
    });
    for (const t of tests) if (ran.has(t) || ran.has(fileOf(t))) left.delete(t);
    if (kept.length > 0) cut.push([head, ...kept.map((k) => k.arg)].join(" "));
  }
  return { commands: cut, missing: tests.filter((t) => left.has(t)) };
}

/** The commands that name none of *files*: they run whole packages (Go, Rust, JVM, Ruby, .NET). */
function packageCommands(commands: string[], files: string[]): string[] {
  const known = new Set(files);
  return commands.filter((c) => !testArgs(c).args.some((a) => known.has(fileOf(a.test))));
}

/** *commands* without the arguments that name a file in *gone*; one that named nothing else goes too. */
function withoutFiles(commands: string[], gone: ReadonlySet<string>): string[] {
  if (gone.size === 0) return commands;
  return commands.flatMap((c) => {
    const { head, args } = testArgs(c);
    const kept = args.filter((a) => !gone.has(fileOf(a.test)));
    if (kept.length === args.length) return [c];
    return kept.length > 0 ? [[head, ...kept.map((k) => k.arg)].join(" ")] : [];
  });
}

/** What *commands* say about the listed tests. */
function commandFacts(commands: string[], list: ListedTest[]): Pick<ReviewTests, "commands" | "packages" | "commanded"> {
  const { missing } = narrowCommands(commands, list.map((t) => t.path));
  return { commands, packages: packageCommands(commands, list.map((t) => t.file)), commanded: list.length - missing.length };
}

interface Found {
  /** The listed tests, in run order. */
  list: string[];
  why: Record<string, string>;
  /** Tests the blast radius ties straight to a changed file. */
  direct: string[];
  changed: ReadonlySet<string>;
  /** Every command known, the selection's and the blast radius's. */
  commands: string[];
}

/**
 * The tests to run first: the ones the change edits and, while they are few,
 * the ones tied straight to a changed file. A change with neither gets the
 * tests that name its files. Never a test that only runs with every change.
 */
function closestTests({ list: listed, why, direct: tied, changed, commands }: Found): ClosestTests {
  const [list, direct] = [listed, tied].map((tests) => [...new Set(tests.map(fileOf))]) as [string[], string[]];
  const all = [...new Set([...listed, ...tied])];
  const known = new Set([...list, ...direct]);
  const pick = (files: string[], what: string): ClosestTests => {
    // A file listed whole already runs each test named in it.
    const tests = files.flatMap((f) => (all.includes(f) ? [f] : all.filter((t) => fileOf(t) === f)));
    const { commands: cut, missing } = narrowCommands(commands, tests);
    const packages = missing.length > 0 ? packageCommands(commands, [...known]) : [];
    return { files, tests, what, commands: cut, withoutCommand: missing, packages };
  };
  const edited = [...changed].filter((p) => known.has(p));
  const others = direct.filter((p) => !changed.has(p));
  if (others.length > 0 && others.length + edited.length <= CLOSEST_MAX)
    return pick(
      [...edited, ...others],
      edited.length > 0 ? "the tests changed here and the ones closest to the changed code" : "the ones closest to the changed code",
    );
  if (edited.length > 0) return pick(edited, "the tests changed here");
  const near = new Set(others);
  if (near.size > 0)
    return pick(list.filter((p) => near.has(p)).slice(0, CLOSEST_MAX), "the ones closest to the changed code");
  const naming = list.filter((p) => evidenceOf(why[p]) === "named-by").slice(0, CLOSEST_MAX);
  return pick(naming, "the tests that name the changed files");
}

const ALWAYS_WHY = "because the index cannot tell what they reach";

/** "3 of them reach the changed code.", or that they name the changed files when that is why all of them run. */
function ownWhy(own: number, total: number, naming: number): string {
  const does = naming === own ? ["names", "name", "the changed files"] : ["reaches", "reach", "the changed code"];
  const who = own < total ? `${formatNumber(own)} of them` : own === 1 ? "It" : "They";
  return `${who} ${own === 1 ? does[0] : does[1]} ${does[2]}.`;
}

/** How the tests the selection keeps apart are tied to the change: a fixture's scope is not an import. */
function apartWhy(scoped: number, closure: number): string[] {
  const parts: string[] = [];
  if (scoped > 0) parts.push(`${formatNumber(scoped)} ${scoped === 1 ? "runs" : "run"} under a conftest.py that reaches it.`);
  if (closure > 0) parts.push(`${formatNumber(closure)} ${closure === 1 ? "imports" : "import"} it only through other files.`);
  return parts;
}

/** "3 of them reach the changed code. The other 108 run with every change, because ..." */
function selectedWhy(t: ChangeTestsBlock, list: ListedTest[], total: number, apart: number): string {
  const always = t.always_run_total ?? 0;
  const own = total - always - apart;
  const parts = apartWhy(t.broadcast_total ?? 0, t.import_closure_total ?? 0);
  if (own > 0) parts.unshift(ownWhy(own, total, list.filter((x) => x.why === WHY["named-by"]).length));
  if (always > 0) parts.push(`${own + apart > 0 ? "The other" : "These"} ${formatNumber(always)} run with every change, ${ALWAYS_WHY}.`);
  return parts.join(" ");
}

type Share = ReturnType<typeof suiteShare>;
type Unit = ReviewTests["unit"];

/** How many test files *total* tests are in; null when the server counted single tests it did not all name. */
function filesIn(t: ChangeTestsBlock, list: ListedTest[], total: number, unit: Unit, share: Share): number | null {
  if (unit === "test file") return total;
  // Kept apart by the selection and not named, so their files are not known.
  if ((t.broadcast_total ?? 0) + (t.import_closure_total ?? 0) > 0) return null;
  const listed = new Set(list.map((x) => x.file)).size;
  if (total <= list.length) return listed;
  return share ? Math.max(share.held, listed) : null;
}

function listNoteOf(t: ChangeTestsBlock, list: ListedTest[], total: number, files: number | null, share: Share, runAll: boolean): string | null {
  if (list.length === 0) return null;
  if (total > list.length) return `The ${formatNumber(list.length)} most likely to fail are listed first.`;
  const always = t.always_run_total ?? 0;
  if (runAll && always > 0) return `${formatNumber(always)} of the ${formatNumber(list.length)} run with every change, ${ALWAYS_WHY}.`;
  if (!runAll && share && files !== null && share.suite > files)
    return `${formatNumber(share.suite - files)} of the ${formatNumber(share.suite)} test files are not needed.`;
  return null;
}

type Result = BlastRadiusResponse;

type Recommendation = NonNullable<Result["test_impact"]>["recommendations"][number];

/** A recommended test with its file in front, so it can be found and compared: `tests/a.py::test_x`. */
function testOf(r: Recommendation): string {
  return !r.test_file || r.test_id === r.test_file || r.test_id.startsWith(`${r.test_file}::`) ? r.test_id : `${r.test_file}::${r.test_id}`;
}

/** The recommended tests that can still run, one row each, and the commands for them. */
function blastTests(result: Result): { recs: Map<string, Recommendation>; gone: Recommendation[]; commands: string[] } {
  const all = result.test_impact?.recommendations ?? [];
  // A current server leaves these out itself; an older one lists a test whose file is deleted.
  const gone = all.filter((r) => r.stale_reason === "test_file_missing");
  const files = new Set(gone.map((r) => fileOf(testOf(r))));
  const recs = new Map(all.filter((r) => !gone.includes(r)).map((r) => [testOf(r), r]));
  return { recs, gone, commands: withoutFiles(result.test_commands ?? [], files) };
}

/** Every test has to run: why, and which go first. */
function wholeSuite(t: ChangeTestsBlock, share: Share, listed: number, unit: Unit) {
  const given = t.reasons.filter(Boolean);
  const all = Math.max(t.reasons_total ?? 0, given.length);
  const more = all > 1 ? ` ${count(all - 1, "more reason")} ${all === 2 ? "is" : "are"} under Show tests.` : "";
  return {
    state: "all" as const,
    figure: "All",
    figureNote: share ? `${formatNumber(share.suite)} test files` : "the whole suite",
    head: listed > 0 ? `Run all tests, ${count(listed, unit === "test" ? "test" : "file")} first.` : "Run all tests.",
    why: (given[0] ? reasonHead(given[0]) : "Nothing narrower is known to cover this change.") + more,
    reasons: given.map(reasonWords),
    moreReasons: all - given.length,
  };
}

/** The index is older than the code around the change, so the list is wide. */
function behindIndex(t: ChangeTestsBlock, what: string, near: number) {
  const behind = t.reasons.join(" ").match(/The index predates (\d+)/)?.[1];
  const first = near > 0 ? `, ${near === 1 ? "1 close one" : `${near} close ones`} first` : "";
  return {
    state: "behind" as const,
    head: `Run ${what}${first}.`,
    why: `The index is older than ${behind ? count(Number(behind), "file") : "files"} changed outside this change, so the tests could not be narrowed.`,
    hint: "Run the whole suite to be sure. For a shorter list, run `repowise update` and open this page again.",
  };
}

/** How much there is to run. The suite is counted in files, so only files are set against it. */
function sizeWords(total: number, unit: Unit, files: number | null, share: Share): { figure: string; figureNote: string; what: string } {
  if (!share || files === null) return { figure: formatNumber(total), figureNote: `${unit}${total === 1 ? "" : "s"}`, what: count(total, unit) };
  const [run, suite] = [formatNumber(files), formatNumber(share.suite)];
  return { figure: run, figureNote: `of ${suite} test files`, what: `${run} of the ${suite} test files` };
}

/** The page's test facts from the change's own selection. */
function fromSelection(review: ChangeReview, result: Result, changed: ReadonlySet<string>): ReviewTests {
  const t = review.tests;
  const why = t.why ?? {};
  const list = [...new Set(t.tests_to_run)].map((path) => ({
    path,
    file: fileOf(path),
    why: whyWords(fileOf(path), why[fileOf(path)], changed),
  }));
  // Counted apart from `total` by the selection, but they still run.
  const apart = (t.broadcast_total ?? 0) + (t.import_closure_total ?? 0);
  const runAll = t.run_all || !SELECTED.has(t.status);
  const total = runAll ? Math.max(t.total, list.length) : t.total + apart;
  const unit = t.tests_to_run_kind === "test_id" ? ("test" as const) : ("test file" as const);
  const share = suiteShare(t);
  const files = filesIn(t, list, total, unit, share);
  const { what, ...size } = sizeWords(total, unit, files, share);
  const commands = review.test_commands ?? [];
  const blast = blastTests(result);
  const closest = closestTests({
    list: list.map((x) => x.path),
    why,
    direct: [...blast.recs.keys()],
    changed,
    commands: [...new Set([...commands, ...blast.commands])],
  });
  const base = {
    total,
    unit,
    measured: t.basis === "measured",
    reasons: [],
    moreReasons: 0,
    closest,
    ...commandFacts(commands, list),
    list,
    listNote: listNoteOf(t, list, total, files, share, runAll),
    hint: null,
    ...size,
  };
  if (runAll) return { ...base, ...wholeSuite(t, share, list.length, unit) };
  if (t.status === "degraded") return { ...base, ...behindIndex(t, what, closest.files.length) };
  if (total === 0)
    return {
      ...base,
      state: "none",
      figure: "0",
      figureNote: "none needed",
      head: "No test needs to run for this change.",
      why: "The index knows of none that this change can reach.",
    };
  return {
    ...base,
    state: "selected",
    head: `Run ${count(total, unit)}${unit === "test" && files !== null ? ` in ${count(files, "file")}` : ""}, the rest can be skipped.`,
    why: selectedWhy(t, list, total, apart),
  };
}

/** Whether the found tests are a floor: coverage missing, partial, degraded or stale. */
export function testsLimited(impact: Result["test_impact"]): boolean {
  if (!impact) return true;
  return ["unavailable", "degraded"].includes(impact.coverage.status) || impact.analysis.partial || impact.analysis.stale;
}

const LINKED = "imports, calls or shared fixtures";

/** Why the blast radius recommends its tests: only coverage shows that one runs the change. */
function foundWhy(total: number, measured: number, edited: number): string {
  if (measured === 0) return `The index links them to these files through ${LINKED}. No coverage data confirms that they run them.`;
  const ran = measured === total ? "Coverage shows that they run these files." : `Coverage shows that ${formatNumber(measured)} of them run these files, the rest are linked to them through ${LINKED}.`;
  return edited > 0 ? `${ran} ${count(edited, "test")} changed after that coverage was measured, so for ${edited === 1 ? "it" : "them"} it may be out of date.` : ran;
}

function foundWords(r: Recommendation, file: string, changed: ReadonlySet<string>): string | null {
  if (changed.has(file)) return WHY["changed-test"]!;
  if (r.basis !== "measured") return null;
  return r.stale ? "ran the changed code before this test changed" : WHY.coverage!;
}

/** The same facts from the tests the blast radius found, for a change without a selection. */
function fromBlast(result: Result, changed: ReadonlySet<string>): ReviewTests {
  const impact = result.test_impact;
  const { recs, gone, commands } = blastTests(result);
  const total = Math.max((impact?.recommendations_total ?? 0) - gone.length, recs.size);
  const measured = (impact?.recommendations_by_primary_basis?.measured ?? 0) - gone.filter((r) => r.basis === "measured").length;
  const edited = [...recs.values()].filter((r) => r.basis === "measured" && r.stale).length;
  const list = [...recs].map(([path, r]) => ({ path, file: fileOf(path), why: foundWords(r, fileOf(path), changed) }));
  const base = {
    total,
    unit: "test" as const,
    measured: measured > 0,
    hint: null,
    reasons: [],
    moreReasons: 0,
    closest: closestTests({ list: list.map((x) => x.path), why: {}, direct: [...recs.keys()], changed, commands }),
    ...commandFacts(commands, list),
    list,
    listNote: total > list.length ? `The first ${formatNumber(list.length)} of ${formatNumber(total)} are listed.` : null,
  };
  if (total === 0)
    return {
      ...base,
      state: "none",
      figure: "0",
      figureNote: "none found",
      head: "No test found for these files.",
      why: testsLimited(impact)
        ? "Coverage data is limited here, so that does not mean none are needed."
        : "No test in the index reaches them.",
    };
  return {
    ...base,
    state: "inferred",
    figure: formatNumber(total),
    figureNote: total === 1 ? "test" : "tests",
    head: `Run ${count(total, "test")}.`,
    why: foundWhy(total, measured, edited),
  };
}

/** The tests facts for one result: *review* undefined or null means no selection was made. */
export function readTests(review: ChangeReview | null | undefined, result: Result, changedFiles: string[]): ReviewTests {
  const changed = new Set(changedFiles);
  return review ? fromSelection(review, result, changed) : fromBlast(result, changed);
}

/** "the 2 closest test files", or the single tests where only those are known: what the closest commands run. */
export function closestRun({ tests, withoutCommand }: ClosestTests): string {
  return `the ${count(tests.length - withoutCommand.length, tests.some((t) => t.includes("::")) ? "closest test" : "closest test file")}`;
}
