import type * as React from "react";
import { AskAboutThis } from "../chat/ask-about-this";
import { AgentBadge, NewContributorBadge, isNewContributor } from "./agent-badge";
import { PriorityBadge } from "./priority-badge";
import { RiskDriverBreakdown, describeDriver } from "./risk-driver-breakdown";
import { CommitFilesTable } from "./commit-files-table";
import { FindingsByFile } from "./findings-by-file";
import { betterSentence, commitDelta, readCommitHealth, worseSentence } from "./commit-health-copy";
import { HealthDeltaLede, type HealthDeltaLedeCopy } from "./health-delta-lede";
import type { HealthDeltaLabels } from "./health-delta-mark";
import { OverviewSection } from "../overview/section";
import { withInlineCode } from "../shared/inline-code";
import { SlashBreaks } from "../shared/file-path";
import { FoldedList } from "../shared/folded-list";
import { formatDateTime, ordinal } from "../lib/format";
import {
  NOT_RANKED,
  SIZE_AND_SPREAD_LABEL,
  TERCILES,
  reconcileSizeAndFixHistory,
} from "./risk-copy";
import type { CommitDetail } from "@repowise-dev/types/git";
import { formatScore } from "@repowise-dev/types/health";
import { ACTION_LINK } from "../shared/link-styles";

/** Above this many files, the list starts collapsed. */
const LONG_FILE_LIST = 10;

export interface CommitDetailCardProps {
  commit: CommitDetail;
  /** Rank of this change's fix density against recent commits, when a live
   *  scorer supplied one. Drives only the reconciliation sentence. */
  fixPercentile?: number | null | undefined;
  /** The primary action beside the verdict, typically the agent prompt. */
  action?: React.ReactNode;
  /** Words for the health mark beside the lede figure. */
  healthLabels?: Partial<HealthDeltaLabels> | undefined;
  /** The lede's words; the host's translations, English by default. */
  ledeCopy?: Partial<HealthDeltaLedeCopy> | undefined;
  /** Where to fix a file's findings (its health view). Without it the
   *  "Got worse" groups carry no link. */
  fileHref?: ((path: string) => string) | undefined;
  /** The file link's word; English by default. */
  openFileLabel?: string | undefined;
  /** The bug-fix mark's word; English by default. */
  fixLabel?: string | undefined;
  LinkComponent?: React.ElementType | undefined;
  className?: string;
}

/**
 * Drill-down for one commit, in the order a reader acts on it: what it did to
 * code health (the verdict, then "Got better", then "Got worse" with each
 * finding's file and line), then the diff-shape review priority as context.
 */
export function CommitDetailCard({
  commit,
  fixPercentile,
  action,
  healthLabels,
  ledeCopy,
  fileHref,
  openFileLabel = "Open file",
  fixLabel = "bug fix",
  LinkComponent,
  className,
}: CommitDetailCardProps) {
  const A = LinkComponent ?? "a";
  const c = commit;
  const files = c.files ?? [];
  const health = c.health ?? null;
  const delta = commitDelta(c.health_delta, health);
  const read = readCommitHealth(c.health_delta, health);
  const counted = read.kind !== null && !read.stale;
  const improvedFiles = (c.health_delta?.files ?? []).filter((f) => (f.change ?? 0) > 0);
  const reconciled = reconcileSizeAndFixHistory(c.risk_percentile, fixPercentile ?? null);

  return (
    <div className={className}>
      <CommitHeader commit={c} fixLabel={fixLabel} />

      <div className="mt-7">
        <HealthDeltaLede
          delta={delta}
          copy={{ label: "What this commit did to code health", ...ledeCopy }}
          markLabels={healthLabels}
          action={action}
        />
      </div>

      {counted && delta && read.better > 0 && (
        <OverviewSection
          className="mt-7"
          title="Got better"
          description={betterSentence(delta)}
        >
          {improvedFiles.length > 0 && (
            <FoldedList plain className="font-mono text-[11px] text-[var(--color-text-secondary)]">
              {improvedFiles.map((f) => (
                <li key={f.path} className="py-0.5 [overflow-wrap:break-word]">
                  <SlashBreaks text={f.path} />{" "}
                  <span className="tabular-nums text-[var(--color-success)]">
                    {f.before != null ? formatScore(f.before) : null} to{" "}
                    {f.after != null ? formatScore(f.after) : null}
                  </span>
                </li>
              ))}
            </FoldedList>
          )}
        </OverviewSection>
      )}

      {counted && health && health.findings.length > 0 && (
        <OverviewSection className="mt-7" title="Got worse" description={worseSentence(health)}>
          <FindingsByFile
            findings={health.findings}
            fileAction={(g) =>
              fileHref ? (
                <A
                  href={fileHref(g.path)}
                  className={`text-xs focus-visible:text-[var(--color-text-primary)] ${ACTION_LINK}`}
                >
                  {openFileLabel}
                </A>
              ) : null
            }
          />
        </OverviewSection>
      )}

      <OverviewSection
        className="mt-7"
        title="Risk context"
        description={riskSentence(c)}
        hint={c.risk_percentile == null ? NOT_RANKED : `${ordinal(Math.round(c.risk_percentile))} percentile`}
        collapsible
        // Open only when health has nothing to say: then it is the only signal.
        defaultOpen={read.kind === null}
      >
        <div className="space-y-3 text-xs text-[var(--color-text-secondary)]">
          <p className="flex flex-wrap items-center gap-2">
            <span className="tabular-nums">
              {SIZE_AND_SPREAD_LABEL}:{" "}
              {c.risk_percentile == null
                ? `${NOT_RANKED}, too few commits before it`
                : `${ordinal(Math.round(c.risk_percentile))} percentile in this repo`}
            </span>
            {c.review_priority && <PriorityBadge priority={c.review_priority} />}
          </p>
          {reconciled && <p>{reconciled}</p>}
          {/* The drivers explain a diff-size statistic that ranks 0.99 against
              lines added, so they are transparency about the model rather
              than the finding a reviewer opened this for. */}
          <details className="group">
            <summary className="cursor-pointer text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]">
              How the diff-shape rank was computed
            </summary>
            <p className="mt-2 max-w-[62ch] text-[var(--color-text-tertiary)]">
              The measurements behind the rank, and the signed points each moved it
              by against the model&apos;s baseline commit. File, directory and
              subsystem counts are left out: they enter the score, but their fitted
              signs are collinearity with diff size rather than a finding.
            </p>
            <RiskDriverBreakdown className="mt-3" drivers={c.drivers} />
          </details>
        </div>
      </OverviewSection>

      {files.length > 0 && (
        <OverviewSection
          className="mt-7"
          title="Where this change lands"
          description="The files this commit touched, and how much bug-fix history each one carries. Unlike the percentile above, this does not grow with the size of the diff."
          hint={`${files.length} file${files.length === 1 ? "" : "s"}`}
          collapsible
          // A long file list is the thing that buries everything below it.
          defaultOpen={files.length <= LONG_FILE_LIST}
        >
          <CommitFilesTable files={files} />
        </OverviewSection>
      )}
    </div>
  );
}

function CommitHeader({ commit: c, fixLabel }: { commit: CommitDetail; fixLabel: string }) {
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="font-mono text-xs text-[var(--color-text-secondary)]">{c.short_sha}</span>
        {c.is_fix && (
          <span className="text-[11px] text-[var(--color-text-tertiary)]">{fixLabel}</span>
        )}
        {c.agent_name && (
          <AgentBadge agentName={c.agent_name} tier={c.agent_autonomy_tier} confidence={c.agent_confidence} />
        )}
        {!c.agent_name && isNewContributor(c.author_commit_count) && (
          <NewContributorBadge commitCount={c.author_commit_count as number} />
        )}
        <AskAboutThis
          context={{ kind: "commit", label: c.short_sha, target: c.sha, targetKind: "commit" }}
          question={`Summarize the intent and impact of commit ${c.short_sha}, and say which files deserve the closest review.`}
          label={`Ask about commit ${c.short_sha}`}
          className="h-6 w-6"
        />
      </div>
      {/* The subject wraps: the one thing here a reader must read in full. */}
      <p className="text-base font-semibold leading-snug text-[var(--color-text-primary)] [overflow-wrap:anywhere] [text-wrap:pretty]">
        {c.subject ? withInlineCode(c.subject) : "(no subject)"}
      </p>
      <p className="text-xs text-[var(--color-text-tertiary)]">
        {c.author_name || "unknown"}
        {c.committed_at ? ` · ${formatDateTime(c.committed_at)}` : ""}
      </p>
      {c.agent_name && c.agent_channel && (
        <p className="text-xs text-[var(--color-text-tertiary)]">
          Attributed through {c.agent_channel}
          {c.agent_confidence ? `, ${c.agent_confidence} confidence` : ""}
        </p>
      )}
    </div>
  );
}

/**
 * The sentence that makes the score mean something.
 *
 * It explains where the commit sits in this repo. The headline already carries
 * the exact percentile; this sentence explains its tercile without inventing a
 * defect probability from the supporting model score.
 */
function riskSentence(c: CommitDetail): string {
  if (c.review_priority == null) return "Too few commits came before this one to rank it.";
  let out = `This commit ${TERCILES[c.review_priority] ?? TERCILES.moderate}`;

  out += ".";

  // `drivers` arrive strongest-first, and only rank-raising ones explain where
  // the change landed. The same wording as the collapsed table below: two
  // vocabularies for one set of drivers reads as two different lists.
  const raising = c.drivers.filter((d) => d.value !== null && d.contribution > 0);
  if (raising.length > 0) {
    out += ` Mostly ${raising.slice(0, 2).map(describeDriver).join(" and ")}.`;
  }

  if (!c.agent_name && isNewContributor(c.author_commit_count)) {
    out += " The author is new to this code.";
  }
  return out;
}
