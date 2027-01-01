import * as React from "react";
import { bandForScore, formatScore, HEALTH_BAND_LABEL } from "@repowise-dev/types/health";
import type { FileDetailResponse } from "@repowise-dev/types/files";
import { AskAboutThis } from "../chat/ask-about-this";
import { EntityHeader, PathIdentity } from "../shared/entity/entity-header";
import { withInlineCode } from "../shared/inline-code";
import { PageLede } from "../shared/page-lede";
import { StatRibbon, type RibbonStat } from "../stats/stat-ribbon";
import { healthBandColor, coverageTextColor } from "../health/tokens";
import { techName } from "../zoom/tech-names";
import { ScoreSplit } from "../health/score-split";
import { formatLOC, formatNumber } from "../lib/format";
import { isMarkdownPath } from "./file-page-tabs";
import { usersUnknown } from "./dependents-text";
import { FileMarks } from "./file-marks";
import { INLINE_LINK } from "../shared/link-styles";

export interface FilePageHeaderProps {
  data: FileDetailResponse;
  /** Route prefix for the repo, e.g. `/repos/:id`. */
  linkPrefix: string;
  /**
   * Deep link into the docs reading surface for this file's page.
   *
   * In the header, so it is reachable from every tab. Omitted when the file has
   * no page. Named "Docs" for the place it goes, not for the Documentation tab.
   */
  wikiHref?: string | undefined;
  LinkComponent?: React.ElementType | undefined;
}

/**
 * The file page's opening: the shared heading, the health score with its band
 * and the sentences that explain it, then the headline figures. Stays a server
 * component.
 */
export function FilePageHeader({
  data,
  linkPrefix,
  wikiHref,
  LinkComponent,
}: FilePageHeaderProps) {
  const A = LinkComponent ?? "a";
  const score = data.health?.metric?.score;

  return (
    <header className="flex flex-col gap-6">
      <EntityHeader
        eyebrow="FILE"
        identity={<PathIdentity path={data.file_path} />}
        actions={
          <>
            {wikiHref && (
              <A
                href={wikiHref}
                className="text-sm font-medium text-[var(--color-text-primary)] hover:underline"
              >
                Read in Docs <span aria-hidden>&rarr;</span>
              </A>
            )}
            <AskAboutThis
              context={{
                kind: "file",
                label: data.file_path,
                target: data.file_path,
                targetKind: "path",
              }}
              question={`What is ${data.file_path} responsible for, and what is risky about changing it?`}
              label="Ask about this file"
              className="self-center"
            />
          </>
        }
      />

      {score != null ? (
        <PageLede
          label="Code health"
          value={formatScore(score)}
          valueColor={healthBandColor(bandForScore(score))}
          unit="out of 10"
          band={{
            label: HEALTH_BAND_LABEL[bandForScore(score)],
            color: healthBandColor(bandForScore(score)),
          }}
          layout="beside"
          figureFooter={
            <ScoreSplit
              categories={data.health?.breakdown?.categories}
              signals={data.health?.signals}
            />
          }
        >
          <FileProse data={data} linkPrefix={linkPrefix} LinkComponent={A} />
        </PageLede>
      ) : (
        <div className="max-w-[62ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          <FileProse data={data} linkPrefix={linkPrefix} LinkComponent={A} />
        </div>
      )}

      <FileMarks data={data} />

      <StatRibbon stats={headerStats(data)} {...(LinkComponent ? { LinkComponent } : {})} />
    </header>
  );
}

/** The sentences that make the figure mean something. Rule 4: the prose is
 *  load-bearing here, not decoration. */
function FileProse({
  data,
  linkPrefix,
  LinkComponent,
}: {
  data: FileDetailResponse;
  linkPrefix: string;
  LinkComponent: React.ElementType;
}) {
  const A = LinkComponent;
  const findings = data.health?.findings.length ?? 0;
  const deduction = data.health?.breakdown?.total_deduction;
  const owner = data.git?.primary_owner;
  const ownerPct = data.git?.primary_owner_commit_pct;
  const ownerLinePct = data.git?.primary_owner_line_pct;
  const commits = data.git?.commit_count_total ?? 0;
  // Two different shares of the same person: blame lines they hold today, and
  // the commits they made. Each is labelled, since they often disagree.
  const ownerShares = [
    ownerLinePct != null ? `${Math.round(ownerLinePct * 100)}% of current lines` : null,
    ownerPct != null ? `${Math.round(ownerPct * 100)}% of commits` : null,
  ].filter(Boolean);

  return (
    <>
      <p>{withInlineCode(fileSummary(data))}</p>
      {findings > 0 && (
        <p className="mt-3">
          {findings === 1 ? "One open finding deducts" : `${formatNumber(findings)} open findings deduct`}
          {deduction != null ? ` ${deduction.toFixed(2)}` : ""} from the score, which is
          calibrated against this file&rsquo;s complexity, static biomarkers and prior fix
          history.
        </p>
      )}
      {owner && (
        <p className="mt-3">
          Mostly written by{" "}
          <A
            href={`${linkPrefix}/owners/${encodeURIComponent(owner)}`}
            className={INLINE_LINK}
          >
            {owner}
          </A>
          {ownerShares.length > 0 && ` (${ownerShares.join(", ")})`}
          {commits > 0 && `, across ${formatNumber(commits)} commit${commits === 1 ? "" : "s"}`}.
        </p>
      )}
    </>
  );
}

/** The headline figures, as a hairline `<dl>` rather than four bordered tiles.
 *  Only figures the payload actually carries — an unmeasured cell is dropped,
 *  not printed as an em dash. */
function headerStats(data: FileDetailResponse): RibbonStat[] {
  const stats: RibbonStat[] = [];
  const nloc = data.health?.metric?.nloc;
  // `data.symbols.length`, not `graph.symbol_count`: the latter is a column on
  // the graph node and the former is the extracted-symbol table, and they can
  // disagree — which read as "Symbols 12" here over "All 9 extracted symbols"
  // one section below. This page can enumerate the second one, so it counts it.
  const symbols = data.symbols.length;
  const coveragePct = data.coverage?.line_coverage_pct ?? data.health?.metric?.line_coverage_pct;

  if (nloc != null) stats.push({ label: "Lines", value: formatLOC(nloc) });
  if (symbols > 0) stats.push({ label: "Symbols", value: formatNumber(symbols) });
  if (data.graph) {
    const unit = data.graph.import_unit;
    if (!usersUnknown(data.graph.in_degree, unit)) {
      const label = unit ? `Its ${unit} depended on by` : "Depended on by";
      stats.push({ label, value: formatNumber(data.graph.in_degree) });
    }
    stats.push({ label: "Depends on", value: formatNumber(data.graph.out_degree) });
  }
  if (coveragePct != null) {
    stats.push({
      label: "Tests",
      value: `${coveragePct.toFixed(0)}%`,
      valueColor: coverageTextColor(coveragePct),
    });
  }
  return stats;
}

/** Synthesised "what is this" one-liner for a file — wiki summary or fallback. */
export function fileSummary(data: FileDetailResponse): string {
  const wiki = data.wiki_page?.summary?.trim();
  if (wiki) return wiki;
  const lang = data.graph?.language;
  const symbols = data.symbols.length;
  const name = data.file_path.split("/").pop() ?? data.file_path;
  if (!data.wiki_page && isMarkdownPath(data.file_path)) return `Markdown file ${name}.`;
  const langPart = lang && lang !== "unknown" ? `${techName(lang)} ` : "";
  return `Undocumented ${langPart}file ${name}${
    symbols ? `, ${symbols} symbol${symbols === 1 ? "" : "s"}` : ""
  }.`;
}
