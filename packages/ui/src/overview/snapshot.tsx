import * as React from "react";
import {
  bandForScore,
  formatScore,
  HEALTH_BAND_LABEL,
  type HealthBand,
} from "@repowise-dev/types/health";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { healthBandColor } from "../health/tokens";
import { formatNumber } from "../lib/format";
import { docPageCount } from "./overview-model";

export interface SnapshotCopy {
  /** The section's accessible name. */
  label: string;
  health: string;
  /** After the score: "/ 10". */
  healthUnit: string;
  band: (band: HealthBand) => string;
  /** Before the first health run. */
  healthEmpty: string;
  /** The backtest, as a caption: "Predicts bugs: 3.2× the 17% baseline". */
  proofLift: (lift: string, baselinePct: number) => string;
  /** The backtest without a lift: "12 of the 20 lowest-scoring files needed a bug fix". */
  proofHits: (hits: number, k: number) => string;
  healthReport: string;
  openReport: string;
  hotspots: string;
  hotspotsCaption: (count: number) => string;
  security: string;
  securityCaption: (high: number) => string;
  tests: string;
  testsCaption: string;
  testsNone: string;
  ownership: string;
  ownershipCaption: (files: number, total: number) => string;
  docs: string;
  /** `prose` null when the server does not split model-written pages out. */
  docsCaption: (pages: number, prose: number | null) => string;
}

export const SNAPSHOT_COPY: SnapshotCopy = {
  label: "Where the codebase stands",
  health: "Code health",
  healthUnit: "/ 10",
  band: (band) => HEALTH_BAND_LABEL[band],
  healthEmpty: "Health has not been calculated yet.",
  proofLift: (lift, pct) =>
    `In past history, the lowest-scoring files needed bug fixes ${lift}× as often as the ${pct}% baseline`,
  proofHits: (hits, k) =>
    `In past history, ${formatNumber(hits)} of the ${formatNumber(k)} lowest-scoring files needed a bug fix`,
  healthReport: "Explore code health",
  openReport: "View repository report",
  hotspots: "Hotspot health",
  hotspotsCaption: (count) =>
    `average of the ${formatNumber(count)} ${count === 1 ? "file" : "files"} changed and fixed most`,
  security: "Security findings",
  securityCaption: (high) =>
    high > 0 ? `in your code, not tests · ${formatNumber(high)} high` : "in your code, not tests · none high",
  tests: "Line coverage",
  testsCaption: "from the latest coverage report",
  testsNone: "No coverage report yet",
  ownership: "Single-author files",
  ownershipCaption: (_files, total) => `of ${formatNumber(total)} files`,
  docs: "Documentation pages",
  docsCaption: (_pages, prose) =>
    prose == null
      ? "in the wiki"
      : prose === 0
        ? "all built from the index"
        : `${formatNumber(prose)} with model-written prose`,
};

export interface SnapshotFigure {
  key: "hotspots" | "security" | "tests" | "ownership" | "docs";
  label: string;
  /** Absent when there is nothing to count yet; the caption then says why. */
  value?: string;
  /** Set small after the value, e.g. "/ 10" for a score. */
  unit?: string;
  caption: string;
  href: string;
  /** An optional setup step that would fill or complete this figure. */
  prompt?: SnapshotPrompt | undefined;
}

/** A quiet link after a figure's caption: "No coverage report yet · add one". */
export interface SnapshotPrompt {
  label: string;
  href: string;
}

/**
 * The host's optional setup steps, each shown on the figure it would fill:
 * `tests` while no coverage report exists, `docs` while the host's ladder has
 * the model-written docs step open. Absent, the figure shows no prompt.
 */
export interface SnapshotPrompts {
  tests?: SnapshotPrompt | undefined;
  docs?: SnapshotPrompt | undefined;
}

export interface SnapshotHrefs {
  base: string;
  /** The tests page; null where the host has none, and the figure is left out. */
  tests: string | null;
  security: string;
}

/**
 * The figures beside the health score, each read from the payload field its
 * own page leads with, so the two agree. A figure the payload cannot back is
 * left out rather than shown as zero.
 */
export function buildSnapshotFigures(
  summary: OverviewSummaryResponse,
  hrefs: SnapshotHrefs,
  copy?: Partial<SnapshotCopy>,
  prompts: SnapshotPrompts = {},
): SnapshotFigure[] {
  const c = { ...SNAPSHOT_COPY, ...copy };
  const { stats, health, explore } = summary;
  const figures: SnapshotFigure[] = [];
  if (stats.hotspot_count > 0 && health.hotspot_health != null) {
    figures.push({
      key: "hotspots",
      label: c.hotspots,
      value: formatScore(health.hotspot_health),
      unit: c.healthUnit,
      caption: c.hotspotsCaption(stats.hotspot_count),
      href: `${hrefs.base}/code-health`,
    });
  }
  if (explore?.security) {
    figures.push({
      key: "security",
      label: c.security,
      value: formatNumber(explore.security.source),
      caption: c.securityCaption(explore.security.source_high),
      href: hrefs.security,
    });
  }
  // A server without the counts cannot say whether a coverage report exists.
  if (explore && hrefs.tests != null) {
    figures.push(
      explore.coverage
        ? {
            key: "tests",
            label: c.tests,
            value: `${explore.coverage.line_coverage_pct.toFixed(1)}%`,
            caption: c.testsCaption,
            href: hrefs.tests,
          }
        : { key: "tests", label: c.tests, caption: c.testsNone, href: hrefs.tests, prompt: prompts.tests },
    );
  }
  const sole = explore?.ownership?.sole_owned_files;
  if (sole != null) {
    figures.push({
      key: "ownership",
      label: c.ownership,
      value: formatNumber(sole),
      caption: c.ownershipCaption(sole, stats.file_count),
      href: `${hrefs.base}/owners`,
    });
  }
  const pages = docPageCount(summary);
  if (pages > 0) {
    figures.push({
      key: "docs",
      label: c.docs,
      value: formatNumber(pages),
      caption: c.docsCaption(pages, stats.doc_prose_page_count ?? null),
      href: `${hrefs.base}/docs`,
      prompt: prompts.docs,
    });
  }
  return figures;
}

const LABEL = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const CAPTION =
  "text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere] [text-wrap:pretty]";
const LINK =
  "inline-flex items-center gap-1 rounded-sm font-medium text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

export interface SnapshotProps {
  summary: OverviewSummaryResponse;
  figures: SnapshotFigure[];
  /** The Code Health page. */
  healthHref: string;
  /** The repo report; omitted where the host has none. */
  reportHref?: string | undefined;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<SnapshotCopy> | undefined;
}

/**
 * Where the codebase stands now: the health score as the one large figure,
 * its band as a word with a small mark, the score's backtest as a caption,
 * and the other standing figures beside it, each a door to its page. Every
 * figure is set in the text colour; size and weight carry the order.
 */
export function Snapshot({
  summary,
  figures,
  healthHref,
  reportHref,
  LinkComponent,
  copy,
}: SnapshotProps) {
  const c = { ...SNAPSHOT_COPY, ...copy };
  const A = LinkComponent ?? "a";
  const { health } = summary;
  const score = health.average_health;
  // The server's band, which is null when too few files were analysed to
  // grade; an older server omits it and the score's own band stands in.
  const band = score == null ? null : health.band !== undefined ? health.band : bandForScore(score);
  const accuracy = health.defect_accuracy;
  const proof =
    accuracy && accuracy.k > 0
      ? accuracy.lift != null
        ? c.proofLift(accuracy.lift.toFixed(1), Math.round(accuracy.base_rate * 100))
        : c.proofHits(accuracy.hits, accuracy.k)
      : null;

  return (
    <section
      aria-label={c.label}
      // Top rule only: the section after it ("Do next") opens with its own.
      className="grid grid-cols-1 gap-8 border-t border-[var(--color-border-default)] pt-7 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] lg:gap-12"
    >
      <div className="flex min-w-0 flex-col gap-2">
        <span className={LABEL}>{c.health}</span>
        {score == null ? (
          <p className="m-0 text-[15px] text-[var(--color-text-secondary)]">{c.healthEmpty}</p>
        ) : (
          <>
            <A href={healthHref} className="group flex items-baseline gap-2 no-underline">
              <span className="text-[52px] font-semibold leading-none tracking-tight tabular-nums text-[var(--color-text-primary)]">
                {formatScore(score)}
              </span>
              <span className="text-[15px] text-[var(--color-text-tertiary)]">{c.healthUnit}</span>
            </A>
            {band ? (
              <span className="flex items-center gap-1.5 text-xs text-[var(--color-text-secondary)]">
                <span
                  aria-hidden
                  className="size-1.5 shrink-0 rounded-full"
                  style={{ background: healthBandColor(band) }}
                />
                {c.band(band)}
              </span>
            ) : null}
            {proof ? (
              <p className="m-0 text-xs leading-relaxed text-[var(--color-text-tertiary)] [text-wrap:pretty]">
                {proof}
              </p>
            ) : null}
          </>
        )}
        <span className="flex flex-wrap gap-x-4 gap-y-1 pt-1 text-xs">
          <A href={healthHref} className={LINK}>
            {c.healthReport} <span aria-hidden>→</span>
          </A>
          {reportHref ? (
            <A href={reportHref} className={LINK}>
              {c.openReport} <span aria-hidden>→</span>
            </A>
          ) : null}
        </span>
      </div>

      {figures.length > 0 ? (
        <ul className="m-0 grid list-none grid-cols-2 gap-x-6 gap-y-5 p-0 sm:grid-cols-3">
          {figures.map((f) => (
            <li key={f.key} className="flex min-w-0 flex-col gap-1 border-t border-[var(--color-border-default)] pt-3">
              {/* The whole figure is the door, caption included; a setup
                  prompt keeps its own link after it. */}
              <A
                href={f.href}
                className="group flex flex-col gap-1 rounded-sm no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
              >
                <span className={`${LABEL} group-hover:text-[var(--color-text-secondary)]`}>{f.label}</span>
                {f.value != null ? (
                  <span className="flex items-baseline gap-1">
                    <span className="text-[22px] font-semibold leading-none tabular-nums text-[var(--color-text-primary)] group-hover:underline underline-offset-2">
                      {f.value}
                    </span>
                    {f.unit ? <span className="text-xs text-[var(--color-text-tertiary)]">{f.unit}</span> : null}
                  </span>
                ) : null}
                {f.prompt ? null : <span className={CAPTION}>{f.caption}</span>}
              </A>
              {f.prompt ? (
                <p className={`m-0 ${CAPTION}`}>
                  {f.caption}
                  {" · "}
                  <A
                    href={f.prompt.href}
                    className="rounded-sm underline decoration-[var(--color-border-hover)] underline-offset-2 hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                  >
                    {f.prompt.label}
                  </A>
                </p>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
