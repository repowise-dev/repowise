"use client";

import useSWR from "swr";
import type { PerformanceOpportunity } from "@repowise-dev/types/health";
import type { MeasuredFunction } from "@repowise-dev/types/runtime-evidence";

import { formatNumber, formatRelativeTimeOrNull } from "../../../lib/format";
import type { PerformanceViewAdapter } from "../adapter";
import { useMeasuredOverview } from "../runtime";
import { isMeasuredHotspot } from "../presentation";
import { EvidenceWordTag } from "../tags";
import { intervalText, plural, rankedCost, shareText, workloadClassLabel } from "../measured-format";
import { Section } from "./layout";

/**
 * What stored profile runs measured on the function this cause edits, from
 * its basis run. Named "runs" because the drawer's evidence section is the
 * static observations. Renders nothing when no run measured the function:
 * no row means unknown, never cheap. A measured hotspot, which has no static
 * observation, falls back to the measurement its detail carried.
 */

const FRESHNESS: Record<NonNullable<MeasuredFunction["freshness"]>, string> = {
  current: "current",
  body_unchanged: "body unchanged",
  stale: "stale",
  superseded: "not in the newest run",
};

function basisLine(fn: MeasuredFunction, cost: ReturnType<typeof rankedCost>): string {
  const parts: string[] = [];
  if (cost.samples != null) {
    parts.push(
      fn.run_samples != null
        ? `${formatNumber(cost.samples)} of ${formatNumber(fn.run_samples)} samples`
        : plural(cost.samples, "sample"),
    );
  }
  parts.push(cost.label);
  const commit = fn.evidence_commit_sha?.slice(0, 7);
  if (commit) parts.push(commit);
  if (fn.freshness) parts.push(FRESHNESS[fn.freshness]);
  const age = formatRelativeTimeOrNull(fn.measured_at, "");
  if (age) parts.push(age);
  return parts.join(" · ");
}

function RunLine({ fn }: { fn: MeasuredFunction }) {
  const measurement = rankedCost(fn);
  const interval = intervalText(measurement.share_low, measurement.share_high);
  const cost =
    fn.ordering_only || measurement.share == null
      ? fn.rank != null
        ? `rank ${formatNumber(fn.rank)}`
        : "measured"
      : `${measurement.prefix}${shareText(measurement.share)}`;
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 border-y border-[var(--color-border-default)] py-2.5 text-xs">
      <span className="font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
        {fn.workload_name ?? "a stored run"}
        {fn.workload_class ? ` · ${workloadClassLabel(fn.workload_class)}` : ""}
      </span>
      <span className="text-right font-mono tabular-nums text-[var(--color-text-primary)]">
        {cost}
        {interval && !fn.ordering_only ? (
          <span className="ml-1.5 text-[var(--color-text-tertiary)]">{interval}</span>
        ) : null}
      </span>
      <span className="col-span-2 font-mono text-[11px] text-[var(--color-text-tertiary)]">
        {basisLine(fn, measurement)}
        {fn.freshness === "stale" ? (
          <span className="ml-1.5">
            <EvidenceWordTag>changed since</EvidenceWordTag>
          </span>
        ) : null}
      </span>
    </div>
  );
}

export function MeasuredRunsSection({
  current,
  adapter,
}: {
  current: PerformanceOpportunity;
  adapter: PerformanceViewAdapter;
}) {
  const load = adapter.getMeasuredFunctions;
  const symbolId = current.intervention_symbol;
  // The tab's own overview read, shared by key: a repository with no stored
  // runs never asks about one function.
  const { data: overview, isLoading: overviewLoading } = useMeasuredOverview(adapter);
  const stored = overview != null && overview.status !== "no_runtime_data";
  const { data, isLoading } = useSWR(
    load && symbolId && stored ? `evidence-function:${adapter.cacheKey}:${symbolId}` : null,
    () => load!({ symbolId: symbolId! }),
    { revalidateOnFocus: false, shouldRetryOnError: false },
  );
  const fn = data?.functions[0];
  if (!fn) {
    // A measured hotspot's evidence is its run, so a host that cannot read the
    // function still shows the measurement its detail carried. Only once the
    // reads settled without a row: while one is in flight the live row may
    // still come, and the carried line would flash before it.
    const settled = !overviewLoading && !isLoading;
    const carried =
      settled && isMeasuredHotspot(current) ? current.evidence[0]?.reason : null;
    return carried ? (
      <Section title="Runs that measured it">
        <p className="text-xs text-[var(--color-text-secondary)]">{carried}</p>
      </Section>
    ) : null;
  }
  const others = (fn.run_count ?? 1) - 1;
  const rankBasis = fn.own_wait_share != null
    ? "The rank is by time spent waiting."
    : "The rank is by self time, with the libraries it calls.";
  const notes = [
    fn.total_share != null && fn.workload_name
      ? `Inclusive share in ${fn.workload_name}: ${shareText(fn.total_share)}, for context.`
      : null,
    fn.rank != null && !fn.ordering_only ? rankBasis : "The run orders functions within itself only.",
    others > 0
      ? `${plural(others, "other run")} also measured it; this is the run its figures come from.`
      : null,
  ].filter(Boolean);
  return (
    <Section title="Runs that measured it">
      <RunLine fn={fn} />
      {notes.length > 0 ? (
        <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">{notes.join(" ")}</p>
      ) : null}
    </Section>
  );
}
