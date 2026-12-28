import { bulletList, pluralS, preamble, repoSuffix, type AiPromptFlavor } from "./shared";
import { formatNumber } from "../../lib/format";
import type { ReviewTests } from "../../blast-radius/review-tests";

// ─────────────────────────────────────────────────────────────────────
// Change review prompt (blast radius of a branch, commit or working tree)
// ─────────────────────────────────────────────────────────────────────

/** What the change is, enough to read its diff. */
export type BlastPromptChange =
  | { kind: "working_tree"; label: string }
  | { kind: "branch"; label: string; base: string; head_sha?: string | null }
  | { kind: "commit"; label: string; sha: string; title?: string | null }
  | {
      kind: "change_request";
      /** The forge's own reference, e.g. `!12` or `#12`. */
      label: string;
      /** What the forge calls one: "merge request", "pull request". */
      term: string;
      title?: string | null;
      /** The two commits the review read; null until the server resolved them. */
      base_sha?: string | null;
      head_sha?: string | null;
    }
  | { kind: "files"; label: string };

export interface BlastPromptInput {
  change: BlastPromptChange;
  /** The analyzed paths, full. */
  changedFiles: string[];
  /** Every path the change touches, when the analysis was capped. */
  changedTotal?: number | undefined;
  /** The screen's one-line verdict, e.g. "Look first: 2 changed files change often or have weak health." */
  status?: string | undefined;
  /** The change-risk rank and what drove it, when the change was scored. */
  risk?: string | undefined;
  /** Source files that import the change; test files that do are counted apart in `tests`; `modules` is null when only part of them is read. */
  reach: { files: number; modules: number | null; direct: number; band: string; tests?: number | undefined };
  /** Changed or directly importing files that carry a signal, with the signals in words. */
  lookFirst: { path: string; changed: boolean; signals: string[] }[];
  /** The page's test facts, so the prompt says what the screen says. */
  tests: ReviewTests;
  /** Files history changes alongside these that the change does not touch. */
  missingPartners: { path: string; partnerOf: string }[];
  /** Owners of the changed files (`of` is how many were analyzed); without `of`, owners of affected files. */
  owners: { name: string; email: string; files: number; of?: number | undefined }[];
  /** A health check run on the change, when the reader ran one. */
  healthCheck?: {
    revspec: string;
    verdict: string;
    findings: { group: string; severity: string; path: string; line: number | null; message: string }[];
  } | undefined;
}

export interface BuildBlastPromptOptions {
  input: BlastPromptInput;
  flavor?: AiPromptFlavor;
  repoName?: string;
}

const FILE_CAP = 15;
const LIST_CAP = 6;

/** *arg* as one shell word: as it is when it is plain, else in quotes. */
function quoted(arg: string): string {
  if (/^[\w@%+=:,./-]+$/.test(arg)) return arg;
  return /^[\w@%+=:,./ -]+$/.test(arg) ? `"${arg}"` : `'${arg.replaceAll("'", "'\\''")}'`;
}

/** The command that shows the change. It is run as it stands, so it names every path and holds no words. */
export function diffCommand(c: BlastPromptChange, files: string[]): string {
  switch (c.kind) {
    case "working_tree":
      return "git diff HEAD && git status --porcelain";
    case "branch":
      return `git diff ${quoted(`${c.base}...${c.label}`)}`;
    case "commit":
      return `git show ${c.sha}`;
    case "change_request":
      if (c.base_sha && c.head_sha) return `git diff ${c.base_sha}...${c.head_sha}`;
      return `git diff HEAD -- ${files.map(quoted).join(" ")}`;
    case "files":
      return `git diff HEAD -- ${files.map(quoted).join(" ")}`;
  }
}

export function changeLine(c: BlastPromptChange): string {
  switch (c.kind) {
    case "working_tree":
      return "Uncommitted working tree (staged, unstaged and untracked)";
    case "branch":
      return `Branch \`${c.label}\` against \`${c.base}\` (merge-base diff)${c.head_sha ? `, head \`${c.head_sha.slice(0, 12)}\`` : ""}`;
    case "commit":
      return `Commit \`${c.sha}\`${c.title ? `: ${c.title}` : ""}`;
    case "change_request":
      return `${c.term.charAt(0).toUpperCase()}${c.term.slice(1)} ${c.label}${c.title ? `: ${c.title}` : ""}${c.head_sha ? `, head \`${c.head_sha.slice(0, 12)}\`` : ""}`;
    case "files":
      return "A hand-picked set of files (not a commit)";
  }
}

function capped<T>(items: T[], cap: number, render: (item: T) => string, rest: (n: number) => string): string {
  const lines = items.slice(0, cap).map(render);
  if (items.length > cap) lines.push(rest(items.length - cap));
  return bulletList(lines);
}

/** What the test list rests on, so an agent never reads it as complete. */
export function testsBasis(t: ReviewTests): string {
  return `The list comes from the code graph${t.measured ? " and measured coverage" : ", not from measured coverage"}, so it can miss a test.`;
}

function reachLine(r: BlastPromptInput["reach"]): string {
  const tests = r.tests ? `; ${formatNumber(r.tests)} test file${pluralS(r.tests)} also import it (tests to run, not reach)` : "";
  if (r.files === 0) return `Reach: no unchanged source file in the index imports it${tests}`;
  const where = r.modules === null ? "" : ` in ${r.modules} module${pluralS(r.modules)}`;
  return `Reach: ${formatNumber(r.files)} source file${pluralS(r.files)}${where} import it within the analyzed depth, ${r.direct} directly${tests}; structural reach ${r.band} (an estimate of spread, not a breakage probability)`;
}

/**
 * The review prompt for one change's blast radius: who it is for is a capable
 * agent, so it carries every fact the screen has (full paths) and the outcome
 * wanted, not a procedure.
 */
export function buildBlastRadiusPrompt({ input: i, flavor = "generic", repoName }: BuildBlastPromptOptions): string {
  const total = i.changedTotal ?? i.changedFiles.length;
  const lead = preamble(flavor, {
    source:
      "Review this change before it lands. Repowise computed the facts below from the dependency graph, git history, test reach and code health of the indexed repository.",
    open: "the diff and the files named below",
    mcpTail:
      "Use `get_change_risk` on the change, `get_risk(changed_files=[...])` for reach and test gaps, and `get_context([...])` on any file below before reading by hand.",
  });

  const facts = bulletList([
    changeLine(i.change),
    `Diff: \`${diffCommand(i.change, i.changedFiles)}\``,
    i.status ? `Screen verdict: ${i.status}` : null,
    i.risk ? `Change risk: ${i.risk}` : null,
    reachLine(i.reach),
  ]);

  const changed = capped(
    i.changedFiles,
    FILE_CAP,
    (p) => `\`${p}\``,
    (n) => `and ${n + (total - i.changedFiles.length)} more (read them from the diff)`,
  );

  const risky = i.lookFirst.length
    ? [
        "## Look at first",
        "",
        bulletList(i.lookFirst.slice(0, LIST_CAP).map((f) => `\`${f.path}\` (${f.changed ? "changed" : "imports a changed file"}): ${f.signals.join(", ")}`)),
        "",
      ]
    : [];

  const { closest } = i.tests;
  const named = closest.withoutCommand.slice(0, LIST_CAP);
  const testsBody = bulletList([
    `${i.tests.head} ${i.tests.why}`,
    i.tests.hint,
    i.tests.total > 0 ? testsBasis(i.tests) : null,
    ...closest.commands.map((c) => `Closest: \`${c}\``),
    ...named.map((p) => `Closest: \`${p}\``),
    ...closest.packages.map((c) => `Runs a whole package: \`${c}\``),
  ]);

  const partners = i.missingPartners.length
    ? [
        "## Usually changes with these, not in this change",
        "",
        capped(
          i.missingPartners,
          LIST_CAP,
          (m) => `\`${m.path}\` (with \`${m.partnerOf}\`)`,
          (n) => `${n} more`,
        ),
        "",
      ]
    : [];

  const ofChanged = i.owners.some((o) => o.of !== undefined);
  const owners = i.owners.length
    ? [
        ofChanged ? "## Owners of the changed files" : "## Owners of the affected files",
        "",
        bulletList(
          i.owners
            .slice(0, 3)
            .map((o) => `${o.name} <${o.email}>, ${o.of !== undefined ? `owns ${o.files} of the ${o.of} changed` : `${o.files}`} file${pluralS(o.of ?? o.files)}`),
        ),
        "",
      ]
    : [];

  // `repowise health check` with no revspec judges committed work against the
  // base, not uncommitted changes, so a working-tree check names no command.
  const checkSubject = !i.healthCheck
    ? ""
    : i.healthCheck.revspec === "working tree"
      ? "the uncommitted changes against HEAD"
      : `\`repowise health check ${i.healthCheck.revspec}\``;
  const check = i.healthCheck
    ? [
        `## Health check: ${i.healthCheck.verdict} (${checkSubject})`,
        "",
        i.healthCheck.findings.length
          ? capped(
              i.healthCheck.findings,
              10,
              (f) => `${f.group} ${f.severity}: \`${f.path}${f.line ? `:${f.line}` : ""}\` ${f.message}`,
              (n) => `${n} more`,
            )
          : "- No finding introduced, worsened or fixed.",
        "",
      ]
    : [];

  return [
    lead,
    "",
    `## The change${repoSuffix(repoName)}`,
    "",
    facts,
    "",
    `## Changed files (${total})`,
    "",
    changed,
    "",
    ...risky,
    "## Tests to run",
    "",
    testsBody,
    "",
    ...partners,
    ...owners,
    ...check,
    "## What I want back",
    "",
    "1. Risks: concrete defects or regressions this diff can cause in the files that import it, each with file:line and why.",
    "2. Missed co-changes: which of the partners above (or others you find) need edits too.",
    "3. Tests: which to run, and the tests that should exist but do not.",
    "4. Verdict: ship, ship after the listed fixes, or rework, in one line.",
    "",
    "Review only; do not edit files unless asked.",
  ].join("\n");
}
