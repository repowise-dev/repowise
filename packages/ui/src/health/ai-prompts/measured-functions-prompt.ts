import type { MeasuredRow, MeasuredRun } from "@repowise-dev/types/runtime-evidence";

import {
  closureText,
  constructedClass,
  databaseText,
  intervalText,
  rowLocation,
  rowSubject,
  shareText,
  workloadClassLabel,
} from "../performance/measured-format";
import { formatNumber } from "../../lib/format";
import {
  bulletList,
  closingSections,
  joinSections,
  pluralS,
  preamble,
  repoSuffix,
  verifySection,
  type AiPromptFlavor,
} from "./shared";

// ─────────────────────────────────────────────────────────────────────
// Functions a stored profile run measured (the measured table's handoff)
// ─────────────────────────────────────────────────────────────────────

const PARTS = {
  source:
    "Repowise ranked the functions below by the self time a stored profile run measured: what each function costs itself, with the libraries it calls and without waits.",
  open: "each function, its callers and its tests",
  mcpTail:
    "For each function, call `get_symbol(\"...\")` with its id for the body, then `get_risk([file])` before editing.",
};

const CONSTRAINTS = [
  "Take the functions in rank order; the rank is by measured self time, with the libraries each one calls.",
  "Read each function before changing it. A function can cost a lot because its callers run it often, and changing the call pattern can beat tuning the body.",
  "One function per change, each independently revertible.",
  "Preserve results exactly.",
  "Run the tests that reach each function before and after its change.",
];

const EXPECTED = [
  "1. For each function: where its time goes, and whether a change is worth making.",
  "2. For each change: the edit, the tests you ran, and why the result is unchanged.",
  "3. How you will re-measure the workload, and what is left.",
];

/**
 * Each caller with the share it drove; a caller that reaches a constructor
 * through `Foo(...)` says "constructs Foo", so the agent reads the call site
 * as building the object, not calling a function.
 */
function callersText(row: MeasuredRow): string {
  const shares = row.caller_shares ?? {};
  const built = constructedClass(row);
  const builders = new Set(row.constructed_by ?? []);
  return row.callers
    .map((c) => {
      const share = shares[c];
      const notes = [
        share != null ? `drove ${shareText(share)} of its time` : null,
        built && builders.has(c) ? `constructs \`${built}\`` : null,
      ].filter(Boolean);
      return notes.length > 0 ? `\`${c}\` (${notes.join(", ")})` : `\`${c}\``;
    })
    .join(", ");
}

/**
 * Where a closure row's time runs. The symbol id names the defining function;
 * the location is the closure's own line when `rowLocation` could place it;
 * the time is in the closure's body.
 */
function closureLine(row: MeasuredRow): string | null {
  const closure = closureText(row);
  if (!closure) return null;
  const several = Boolean(row.closure?.several);
  const body = several ? "those closures' bodies" : "that closure's body";
  const names =
    !several && row.closure?.line != null
      ? "The symbol id names the function that defines it and the location is the closure's line"
      : "The symbol id and location name the function that defines it";
  return `   - Closure: ${closure}. ${names}; the time is in ${body}.`;
}

function entry(row: MeasuredRow, index: number, orderingOnly: boolean): string {
  const interval = intervalText(row.share_low, row.share_high);
  const cost =
    orderingOnly || row.share == null
      ? `rank ${row.rank}`
      : `${shareText(row.share)} of the run${interval ? ` (${interval})` : ""}, rank ${row.rank}`;
  const lines = [
    `${index + 1}. \`${rowSubject(row)}\` in \`${rowLocation(row)}\`: ${cost}`,
    `   - Symbol id: \`${row.symbol_id}\``,
  ];
  const closure = closureLine(row);
  if (closure) lines.push(closure);
  if (row.next_step) {
    lines.push(`   - Next step: ${row.next_step.next}`);
    lines.push(`   - Why: ${row.next_step.why}`);
  } else if (row.verdict?.reason) {
    // No step: whether to act here at all, and why not.
    lines.push(`   - Verdict: ${row.verdict.kind}, ${row.verdict.reason}`);
  }
  if (!orderingOnly && row.inclusive != null) {
    lines.push(`   - Total time, with what it calls: ${shareText(row.inclusive)} of the run`);
  }
  if (row.database) {
    // Beside the share, never in it: the profile does not see the wait.
    lines.push(`   - Database: ${databaseText(row.database)}`);
  }
  if (row.callers.length > 0) lines.push(`   - Production callers: ${callersText(row)}`);
  if (row.tests && row.tests.length > 0) {
    const label = row.tests_basis === "per_test_map" ? "Tests that ran it" : "Nearest tests by call graph";
    lines.push(`   - ${label}: ${row.tests.map((t) => `\`${t}\``).join(", ")}`);
  }
  if (row.verify && row.verify_basis === "workload") {
    // A workload check: a rerun for an entry point or load test, the next window for production.
    const commands = row.verify.split("\n").filter(Boolean);
    if (commands.length > 1) {
      lines.push(`   - How to check a fix: ${commands.map((c) => `\`${c}\``).join(" then ")}`);
    } else {
      lines.push(`   - How to check a fix: ${row.verify}`);
    }
  } else if (row.verify) {
    lines.push(`   - Benchmark to run before and after: \`${row.verify}\``);
  }
  if (row.on_static_findings && row.on_static_findings.length > 0) {
    lines.push(
      `   - Static performance causes on it: ${row.on_static_findings.map((id) => `\`${id}\``).join(", ")}`,
    );
  }
  return lines.join("\n");
}

export interface BuildMeasuredFunctionsPromptOptions {
  run: MeasuredRun;
  rows: MeasuredRow[];
  flavor?: AiPromptFlavor;
  repoName?: string;
}

export function buildMeasuredFunctionsPrompt({
  run,
  rows,
  flavor = "generic",
  repoName,
}: BuildMeasuredFunctionsPromptOptions): string {
  const files = Array.from(new Set(rows.map((r) => r.file_path)));
  const commit = run.commit ? ` at commit \`${run.commit.slice(0, 7)}\`` : "";
  return joinSections([
    preamble(flavor, PARTS),
    "",
    `## Measured in \`${run.workload_name}\`${repoSuffix(repoName)}`,
    "",
    bulletList([
      `Run: the ${workloadClassLabel(run.workload_class)} workload \`${run.workload_name}\`${commit}${
        run.samples != null ? `, ${formatNumber(run.samples)} samples` : ""
      }.`,
      run.repo_self_share != null
        ? `Repo code itself explains ${shareText(run.repo_self_share)} of the run; the rest is libraries and waits. A change here moves that share and the library calls the function makes.`
        : null,
      run.ordering_only
        ? "A deterministic tracer ran, so the rank orders the functions and no share is given."
        : null,
      run.note ? `Note: ${run.note}.` : null,
      ...(run.covering ?? []).map(
        (c) => `Start at \`${c.symbol_id}\`: it ${c.reason}.`,
      ),
      run.changed_since?.length
        ? `Changed since this run, so no longer ranked: ${run.changed_since
            .map((c) => `\`${c.symbol_id}\` (${shareText(c.share)})`)
            .join(", ")}. Run the workload again before trusting their place.`
        : null,
      `Functions: **${rows.length}** in ${files.length} file${pluralS(files.length)}.`,
    ]),
    "",
    rows.map((row, i) => entry(row, i, run.ordering_only)).join("\n\n"),
    "",
    verifySection(null, files.slice(0, 5)),
    `Then run \`${run.workload_name}\` the way it was profiled and add the new run, so the next ranking measures the change.`,
    "",
    ...closingSections(CONSTRAINTS, EXPECTED),
  ]);
}
