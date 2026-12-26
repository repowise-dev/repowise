"use client";

/**
 * The Tests tab on the inferred basis: what the dependency graph knows about
 * which files a test reaches, when no coverage report was ever ingested.
 *
 * This replaces a dead end. The tab used to answer "no coverage report" with
 * setup instructions and the line "Nothing is inferred: we read the lines your
 * tests really executed", which stopped being true the moment the graph could
 * answer the question, and read as the product apologising for something it had
 * just fixed.
 *
 * Three rules run through every figure here, all inherited from the core and
 * none of them negotiable:
 *
 * **No percentage, and no bar.** Reaching is a file-level fact with no line
 * attribution behind it, so a ratio built from it would be a coverage figure the
 * data cannot support. Counts only. That is also why the hero is a small
 * integer rather than "1,074 of 2,185 files reached", which begs for a bar and a
 * bar is a percentage.
 *
 * **No health-band colour on inferred data.** Green, amber and red are reserved
 * for health readouts where they carry a band. Painting "nothing reaches this"
 * red would make a static reading look like a measurement.
 *
 * **A relationship, not a score.** The strongest thing this tab can say is
 * "these six tests run this file", and it says that. The moment it becomes a
 * number on a scale we have rebuilt the confusion both core changes spent all
 * their care avoiding.
 */

import { formatScore } from "@repowise-dev/types/health";
import { useMemo, useState, type ReactNode } from "react";
import type {
  HealthCoverageResponse,
  HealthFinding,
  InferredTestMap,
  ReachedFileRow,
} from "@repowise-dev/types/health";

import { OverviewSection } from "../overview/section";
import { PageLede } from "../shared/page-lede";
import { ResponsiveTable, type ResponsiveColumn } from "../shared/responsive-table";
import { ResultsFooter } from "../shared/results-footer";
import { formatNumber } from "../lib/format";

import { RiskCoverageScatter } from "./risk-coverage-scatter";
import { scoreBadgeClass } from "./tokens";
import { COVERAGE_REPORT_FORMATS_LABEL } from "./coverage-formats";
import { CiHint } from "../shared/ci-hint";

/** Below this, a file no test reaches is worth leading with. */
const AT_RISK_SCORE = 6;

/** The floor statement the hero and the list share. */
export const UNREACHED_TITLE = "No test reaches these through the graph";

/** A file no test reaches that owes one: generated, vendored, build, tooling,
 * example and migration code never does, and a file the graph cannot answer for
 * is no gap either. */
export function isGap(f: ReachedFileRow): boolean {
  return !f.reached && !f.not_applicable && !f.cannot_tell;
}

/** Says how many files owe no test, so the two counts above read as the whole. */
/** The one line under the figure: where the counts come from and what they leave out. */
function ReachLine({ map }: { map: InferredTestMap }) {
  const left = map.files_not_applicable ?? 0;
  const unknown = map.files_cannot_tell ?? 0;
  return (
    <p>
      Inferred from the dependency graph. A test reaches{" "}
      <strong className="font-semibold text-[var(--color-text-primary)]">
        {formatNumber(map.files_reached)} of {formatNumber(map.files_total)} files
      </strong>
      {left > 0
        ? `, and ${formatNumber(left)} ${left === 1 ? "file that owes no test is" : "files that owe no test are"} left out.`
        : "."}
      {unknown > 0
        ? ` For ${formatNumber(unknown)} more it cannot tell: only a longer chain of imports links a test to ${unknown === 1 ? "it" : "them"}.`
        : null}
    </p>
  );
}

/** The longer account of a figure, one click away so the page reads in a line. */
function HowCounted({ children }: { children: ReactNode }) {
  return (
    <details className="group mt-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">
      <summary className="w-fit cursor-pointer list-none text-[var(--color-text-tertiary)] underline-offset-2 hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] [&::-webkit-details-marker]:hidden">
        How this is counted
      </summary>
      <div className="mt-2 flex max-w-[62ch] flex-col gap-2 [text-wrap:pretty]">{children}</div>
    </details>
  );
}

export function InferredTestsView({
  data,
  untestedFindings,
  onOpenFile,
  unreachedTitle = UNREACHED_TITLE,
  coverageCommand,
  addReportShown = true,
}: {
  data: HealthCoverageResponse;
  untestedFindings: HealthFinding[];
  onOpenFile: (path: string) => void;
  /** Localised {@link UNREACHED_TITLE}. */
  unreachedTitle?: string | undefined;
  coverageCommand?: string | undefined;
  /** The closing "add a coverage report" section; a host whose page already
   *  shows the coverage setup step turns it off so the ask is made once. */
  addReportShown?: boolean | undefined;
}) {
  const map = data.inferred as InferredTestMap;
  const PAGE = 25;
  const [visible, setVisible] = useState(PAGE);

  const points = useMemo(
    () =>
      map.files
        .filter((f) => f.health_score != null && (f.reached || isGap(f)))
        .map((f) => ({
          file_path: f.file_path,
          health_score: f.health_score!,
          line_coverage_pct: null,
          nloc: f.nloc ?? 0,
          reached: f.reached,
        })),
    [map.files],
  );

  // The hero. Scoped to what is actionable rather than to the whole repo: a
  // small integer cannot be misread as coverage. Counted from the same rows as
  // the list below, so the two can never describe different sets.
  const atRisk = useMemo(
    () =>
      map.files.filter(
        (f) => isGap(f) && f.health_score != null && f.health_score < AT_RISK_SCORE,
      ).length,
    [map.files],
  );

  // The untested-hotspot findings only order the list (churn and dependents
  // make a gap there cost more); they never add or remove a row.
  const ranked = useMemo(() => {
    const rank = new Map(untestedFindings.map((f, i) => [f.file_path, i]));
    return map.files
      .filter(isGap)
      .sort((a, b) => {
        const ra = rank.get(a.file_path);
        const rb = rank.get(b.file_path);
        if (ra != null && rb != null) return ra - rb;
        if (ra != null) return -1;
        if (rb != null) return 1;
        return (a.health_score ?? 10) - (b.health_score ?? 10);
      });
  }, [map.files, untestedFindings]);

  const trimmed = map.files_total > map.files.length;

  const columns: ResponsiveColumn<(typeof ranked)[number]>[] = [
    {
      key: "file_path",
      header: "File",
      priority: 1,
      render: (f) => (
        <span
          className="block truncate font-mono text-xs text-[var(--color-text-primary)]"
          title={f.file_path}
        >
          {f.file_path}
        </span>
      ),
    },
    {
      key: "nloc",
      header: "Lines",
      priority: 3,
      align: "right",
      render: (f) => (
        <span className="tabular-nums text-[var(--color-text-tertiary)]">
          {f.nloc ?? "—"}
        </span>
      ),
    },
    {
      key: "health_score",
      header: "Code health",
      priority: 2,
      align: "right",
      render: (f) =>
        f.health_score == null ? (
          <span className="text-[var(--color-text-tertiary)]">—</span>
        ) : (
          <span
            className={`inline-block rounded px-1.5 py-0.5 text-xs font-semibold ${scoreBadgeClass(f.health_score)}`}
          >
            {formatScore(f.health_score)}
          </span>
        ),
    },
  ];

  return (
    <div className="flex flex-col gap-6 sm:gap-8">
      <PageLede
        label={unreachedTitle}
        value={formatNumber(atRisk)}
        unit={atRisk === 1 ? "weak file" : "weak files"}
        layout="beside"
      >
        {/* One block, so the line and its account stay in one column of the lede. */}
        <div className="break-inside-avoid">
          <ReachLine map={map} />
          <HowCounted>
            <p>
              A file is reached when a test calls into it, imports it directly or
              through a test helper or its own package, or is named for it. A longer chain
              of imports loads a file without showing that a test runs it, so those files
              read as &ldquo;cannot tell&rdquo;, except in Java, which loads a class only
              when something uses it. Your {formatNumber(map.test_file_count)} test
              files reach {formatNumber(map.files_reached)} files, and the graph finds no
              test for {formatNumber(map.files_not_reached)}. Generated,
              vendored, build, tooling, example and migration code owes no test, so it is
              not counted as unreached.
            </p>
            <p>
              The figure counts the unreached files that also score as weak. Treat the
              list as a floor. It misses code a framework invokes rather than your code
              calling it, such as route handlers, CLI commands and plugin registries.
              Reaching is not executing either, so &ldquo;a test reaches this&rdquo; is
              safe to trust and &ldquo;this much is tested&rdquo; is something it cannot
              tell you.
            </p>
          </HowCounted>
        </div>
      </PageLede>

      <OverviewSection
        title="Health against tests"
        description="Each file by its health score, split by whether a test reaches it. Click a file to open it."
      >
        <RiskCoverageScatter
          basis="inferred"
          points={points}
          onSelect={(p) => onOpenFile(p.file_path)}
        />
        <HowCounted>
          <p>
            Each file sits at its 0 to 10 defect-health score (higher is healthier),
            sized by lines of code. There is no percentage axis because there is no
            line-level evidence to build one from. The left column, weak code no test
            reaches through the graph, is what this page lists below.
          </p>
        </HowCounted>
      </OverviewSection>

      <OverviewSection
        title={unreachedTitle}
        description="Worst health first, and the files the untested-hotspot marker flagged lead the list because churn and dependents make a gap there cost more. Code a framework invokes (routes, CLI commands, plugin registries) can land here with tests behind it, so open a file to check before writing tests for it."
      >
        <div className="border-t border-[var(--color-border-default)]">
          <ResponsiveTable
            columns={columns}
            rows={ranked.slice(0, visible)}
            rowKey={(f) => f.file_path}
            onRowClick={(f) => onOpenFile(f.file_path)}
            stacked="sm"
            bare
          />
          {ranked.length > 0 ? (
            <ResultsFooter
              shown={Math.min(visible, ranked.length)}
              total={ranked.length}
              hasMore={visible < ranked.length}
              onLoadMore={() => setVisible((v) => v + PAGE)}
              noun="files"
            />
          ) : null}
        </div>
        {trimmed ? (
          <p className="text-xs text-[var(--color-text-tertiary)]">
            Ranked over {formatNumber(map.files.length)} of{" "}
            {formatNumber(map.files_total)} files, capped so one tab does not pull
            the whole repository. The counts above are the repository&apos;s.
          </p>
        ) : null}
      </OverviewSection>

      {addReportShown && <AddResolutionSection coverageCommand={coverageCommand} />}
    </div>
  );
}

/**
 * The report as added resolution, not as the price of entry.
 *
 * The old copy sat under "No coverage report ingested yet" and read as a wall.
 * It is the same two commands; what changed is that the reader now arrives here
 * having already been answered, so the argument is what a report buys rather
 * than what its absence costs. The X axis spreading from two positions into a
 * continuum is the most honest one-line version of that.
 */
function AddResolutionSection({
  coverageCommand,
}: {
  /** The command that adds a report here. Absent or empty shows none, for a
   *  reader who cannot add one (a hosted non-owner). */
  coverageCommand?: string | undefined;
}) {
  return (
    <OverviewSection
      title="Sharpen this with a coverage report"
      description="Everything above is read from the dependency graph and needs no setup. A report adds what the graph structurally cannot see: which lines actually ran."
    >
      <div className="flex max-w-[62ch] flex-col gap-3 border-t border-[var(--color-border-default)] pt-4">
        <p className="text-xs leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          Hand us a report and the two columns above become a continuous axis,
          every file moves to its own coverage figure, and the untested-hotspot
          list narrows from &ldquo;no test reaches this&rdquo; to the lines no test
          executed. Reaching becomes measuring.
        </p>
        {coverageCommand ? (
          <>
            <pre className="w-fit overflow-x-auto rounded-md bg-[var(--color-bg-inset)] px-3 py-2 font-mono text-xs text-[var(--color-text-primary)]">
              {coverageCommand}
            </pre>
            <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
              {COVERAGE_REPORT_FORMATS_LABEL}
            </p>
          </>
        ) : null}
        <CiHint command="repowise coverage check" checks="the lines each change touched" />
      </div>
    </OverviewSection>
  );
}
