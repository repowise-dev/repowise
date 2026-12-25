import type { BenchmarkRow, MeasuredFunction, MeasuredRow } from "@repowise-dev/types/runtime-evidence";

import { formatNumber, formatPercent } from "../../lib/format";
import { humanizeToken, symbolSubject } from "./presentation";

/**
 * Words and figures for runtime evidence, shared by the measured table, the
 * status strip and the agent prompt so each says a run's basis the same way.
 */

/** `entry_point` reads "entry point". */
export function workloadClassLabel(workloadClass: string): string {
  return humanizeToken(workloadClass).toLowerCase();
}

/** A share of the run: 0.029 reads "2.9%". */
export function shareText(share: number): string {
  return formatPercent(share, 1);
}

/** A wait rank has no self-time interval or sample count of its own. */
export function rankedCost(row: MeasuredRow | MeasuredFunction) {
  // On function details wait_share is the whole run's split.
  const waits = "self_share" in row ? row.own_wait_share : row.wait_share;
  if (waits != null) {
    return {
      label: "waits",
      prefix: "waits ",
      share: waits,
      share_low: null,
      share_high: null,
      samples: null,
    };
  }
  const share = "self_share" in row ? row.self_share : row.share;
  const { share_low, share_high, samples } = row;
  return { label: "self with libraries", prefix: "", share, share_low, share_high, samples };
}

/** The share's interval, "2.5 to 3.4%", or null when the run counted no samples. */
export function intervalText(low: number | null, high: number | null): string | null {
  if (low == null || high == null) return null;
  return `${(low * 100).toFixed(1)} to ${shareText(high)}`;
}

/**
 * `Foo` on a Python `Foo.__init__` row whose listed callers reach it through
 * `Foo(...)`: the class they construct, marked "constructs Foo" as the CLI and
 * MCP mark it (core `constructs_label`). Null when no caller constructs it.
 */
export function constructedClass(row: Pick<MeasuredRow, "symbol_id" | "constructed_by">): string | null {
  if (!row.constructed_by?.length) return null;
  const segments = row.symbol_id.split("::");
  // Core sends `constructed_by` only on `path::Foo::__init__`; `Foo#2` is an id payload.
  const owner = segments.length >= 3 ? segments[segments.length - 2]!.replace(/#\d+$/, "") : null;
  return owner || null;
}

/**
 * A profile row's database time, as the CLI's `database:` line words it (core
 * `database_words`): `its statements took 87% of the "db" window's statement
 * time (2 statements, 1,302 calls, 142 ms mean)`. Beside the CPU share, never
 * in it: a CPU profile does not see the wait. A window that stored no
 * statement time has no share and no figure to quote, so it says so.
 */
export function databaseText(db: NonNullable<MeasuredRow["database"]>): string {
  const counts = [
    plural(db.statements, "statement"),
    plural(db.calls, "call"),
    db.mean_ms != null ? `${Number(db.mean_ms.toPrecision(3))} ms mean` : null,
  ].filter(Boolean);
  const where = `the "${db.workload_name}" window`;
  return db.share != null
    ? `its statements took ${formatPercent(db.share)} of ${where}'s statement time (${counts.join(", ")})`
    : `its statements ran in ${where}, which stored no statement time (${counts.join(", ")})`;
}

/**
 * A row's name. A row whose time ran in a closure its function defines takes
 * the server's label, as the CLI does (core `_row_label`): `setState, a closure
 * defined in createStoreImpl (line 66)`, or `closures defined in ...` for
 * several. Every other row keeps its symbol's name.
 */
export function rowSubject(row: Pick<MeasuredRow, "symbol_id" | "closure" | "label">): string {
  return row.closure && row.label ? row.label : symbolSubject(row.symbol_id);
}

/**
 * The CLI's `closure:` line (core `_closure_words`): how much of a row's time
 * ran in the closure it names while the defining function was not running.
 * Null on a row whose own function holds most of its time.
 */
export function closureText(row: Pick<MeasuredRow, "closure">): string | null {
  const closure = row.closure;
  if (!closure) return null;
  const which = closure.several ? "closures" : "the closure";
  return `${formatPercent(closure.share)} of its time runs in ${which} while the function that defines it is not running (after it returned, or on another thread or task)`;
}

/** What a verdict's kind says first: "Covered", "Waits", ... */
const VERDICT_LEAD: Record<string, string> = {
  act: "Act",
  covered: "Covered",
  waits: "Waits",
  expected: "Expected",
  investigate: "Investigate",
};

/**
 * Whether to act on a row, in one line: "Act: <next step>" when a rule names
 * it, else the verdict's reason ("Waits: 72% of its time writes the response
 * ..."). Null on a row with no verdict (a unit-test run, or a run that
 * recorded nothing inside its functions).
 */
export function verdictText(row: Pick<MeasuredRow, "verdict" | "next_step">): string | null {
  const verdict = row.verdict;
  if (!verdict) return null;
  const text = verdict.kind === "act" ? row.next_step?.next : verdict.reason;
  return text ? `${VERDICT_LEAD[verdict.kind] ?? verdict.kind}: ${text}` : null;
}

/**
 * `path:line`: the closure's own line when the row's time ran in one closure
 * the server placed (the line its title names), else the line where the
 * function starts when the index still holds it.
 */
export function rowLocation(
  row: Pick<MeasuredRow, "file_path" | "lines"> & Partial<Pick<MeasuredRow, "closure">>,
): string {
  const closureLine = row.closure && !row.closure.several ? row.closure.line : null;
  const line = closureLine ?? row.lines?.[0];
  return line != null ? `${row.file_path}:${line}` : row.file_path;
}

/** 1234.5 reads "1,234.5", 0.00012 reads "0.00012": enough figures to compare. */
const perOpFigure = (v: number) =>
  Math.abs(v) >= 1 || v === 0 ? formatNumber(Math.round(v * 10) / 10) : String(Number(v.toPrecision(2)));

/**
 * A benchmark's figures per operation, "1,234.5 ns/op · 12 allocs/op · 2,048 B/op".
 * A figure the tool did not report is left out, never read as zero.
 */
export function perOpText(
  row: Pick<BenchmarkRow, "time" | "unit" | "allocs_per_op" | "bytes_per_op">,
): string {
  return [
    row.time != null ? `${perOpFigure(row.time)} ${row.unit ? `${row.unit}/op` : "per op"}` : null,
    row.allocs_per_op != null ? `${perOpFigure(row.allocs_per_op)} allocs/op` : null,
    row.bytes_per_op != null ? `${perOpFigure(row.bytes_per_op)} B/op` : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${formatNumber(n)} ${n === 1 ? one : many}`;
}

/**
 * Tests a function lists at most (core's `_MEASURED_TESTS`).
 * A list this long may have more, so it reads "3+".
 * Ceiling: a mirrored constant; the upgrade is the server sending a flag.
 */
export const ROW_TESTS_CAP = 3;

/** Null when the function was never mapped to tests: unknown, not none. */
export function testsText(tests: readonly string[] | null): string {
  if (tests == null) return "tests unknown";
  if (tests.length >= ROW_TESTS_CAP) return `${formatNumber(tests.length)}+ tests`;
  return tests.length === 0 ? "no tests found" : plural(tests.length, "test");
}
