import type { NextAction } from "@repowise-dev/types/generated/http";
import type { StepAsks } from "@repowise-dev/ui/health";
import { stepsForView, type StepRow } from "@repowise-dev/ui/setup/step-states";

/** The Production page's view id: setup rows whose payoff lands here carry it. */
export const PRODUCTION_VIEW = "repo.production";

/** The generic evidence steps: profiles and benchmarks, through `repowise evidence setup`. */
const EVIDENCE_RULES: readonly string[] = ["evidence_found", "runtime_missing"];

/** One step the empty page offers, with what its card needs beyond the row. */
export interface ProductionOffer {
  step: StepRow;
  /** The catalog id of the plugin it connects; null for any other step. */
  plugin: string | null;
  /** The command that shows the step worked (a plugin's first sync); null when there is none. */
  verify: string | null;
  /** What in the repository suggested it, e.g. "sentry-sdk in pyproject.toml"; null when the row names nothing. */
  found: string | null;
}

/**
 * Which of the page's three step states shows.
 * - `pending`: the Setup payload or the runs list is not read yet.
 * - `empty`: nothing is stored (no profile, no window, no error run) and a
 *   step is open: the body is the step, beside what Repowise knows now.
 * - `band`: something is stored and a step (or a stale refresh) is open: one
 *   band under the header.
 * - `full`: no step is open; the page as it is.
 */
export type ProductionState =
  | { kind: "pending" }
  | { kind: "empty"; offers: ProductionOffer[] }
  | { kind: "band" }
  | { kind: "full" };

/** Open Production rows in served order, each with its step. */
function productionRows(
  actions: readonly NextAction[] | undefined,
): { row: NextAction; step: StepRow }[] {
  const rows = (actions ?? []).filter(
    (a) => a.tier === "improve_signal" && a.view === PRODUCTION_VIEW,
  );
  const steps = stepsForView(rows, PRODUCTION_VIEW);
  return rows.map((row, i) => ({ row, step: steps[i]! }));
}

/**
 * A plugin step's last command, its first sync, when the step has more than
 * one: a single command (OpenTelemetry's evidence plan) is the step itself,
 * not a check.
 */
function verifyOf(row: NextAction): string | null {
  const commands = row.commands ?? [];
  if (row.rule !== "plugin_suggested" || commands.length < 2) return null;
  const last = commands[commands.length - 1]?.cli ?? null;
  return last && last !== row.command ? last : null;
}

/**
 * What the empty page offers: a card per connection step (each suggested
 * plugin, a source to sync), and profiles or benchmarks already on disk
 * (`evidence_found`); with none of those, the generic evidence step.
 */
export function productionOffers(
  actions: readonly NextAction[] | undefined,
): ProductionOffer[] {
  const rows = productionRows(actions).filter(
    ({ row }) => row.rule !== "runtime_stale",
  );
  const connect = rows.filter(({ row }) => row.rule !== "runtime_missing");
  return (connect.length > 0 ? connect : rows).map(({ row, step }) => ({
    step,
    plugin: row.plugin ?? null,
    verify: verifyOf(row),
    found: row.why?.find((w) => w.label === "found")?.value ?? null,
  }));
}

/**
 * The page's state from the Setup payload's rows (uncapped) and how many
 * runtime runs are stored. `settled` is false until the payload is read (or
 * failed); `runs` is undefined until the list is read and null when it failed,
 * which never reads as empty.
 */
export function productionState(
  actions: readonly NextAction[] | undefined,
  settled: boolean,
  runs: number | null | undefined,
): ProductionState {
  if (!settled || runs === undefined) return { kind: "pending" };
  const offers = productionOffers(actions);
  if (runs === 0 && offers.length > 0) return { kind: "empty", offers };
  return productionRows(actions).length > 0
    ? { kind: "band" }
    : { kind: "full" };
}

/**
 * What the page leaves out because the band or the empty body already asks
 * for it: PerformanceView's own connect and stale asks, and the errors
 * section's tracker line while the step up is that tracker's plugin step.
 * While pending, every ask waits, so none flashes before the band.
 */
export function pageAsks(
  state: ProductionState,
  band: { step: StepRow | null; shown: boolean },
  actions: readonly NextAction[] | undefined,
): { stepAsks: StepAsks; hideTracker: boolean } {
  if (state.kind === "pending" || state.kind === "empty") {
    return { stepAsks: { connect: true, stale: true }, hideTracker: true };
  }
  const rule = band.shown ? band.step?.rule : undefined;
  // The band shows the first open row, so the tracker line steps aside only
  // when that row is the tracker's own plugin step.
  const first = productionRows(actions)[0]?.row;
  const trackerUp =
    rule === "plugin_suggested" &&
    first?.rule === "plugin_suggested" &&
    first.surface === "performance";
  return {
    stepAsks: {
      connect: rule !== undefined && EVIDENCE_RULES.includes(rule),
      stale: rule === "runtime_stale",
    },
    hideTracker: trackerUp,
  };
}
