"use client";

import type { SymbolDetailData } from "@repowise-dev/types/symbols";
import { formatScore } from "@repowise-dev/types/health";
import { SYMBOL_FIX_TITLE } from "../git/fix-history-badge";
import { scoreTextColor } from "../health/tokens";
import {
  formatNumber,
  formatRelativeTimeOrNull,
  formatTopPercentile,
  topPercent,
} from "../lib/format";
import { cn } from "../lib/cn";
import { FactList, type Fact } from "../shared/fact-list";
import { FilePath } from "../shared/file-path";
import { FoldedList } from "../shared/folded-list";
import { ACTION_LINK } from "../shared/link-styles";
import { DetailSection } from "../shared/sheet-parts";
import { StatRibbon, type RibbonStat } from "../stats/stat-ribbon";
import { SymbolCallGraph } from "./symbol-call-graph";
import { importancePercent } from "./symbol-words";

export interface SymbolDetailBodyProps {
  data: SymbolDetailData;
  /** Build an href to a sibling symbol page. */
  symbolHref?: (symbolId: string) => string;
  /** Build an href to the parent file page. */
  fileHref?: (filePath: string) => string;
  /** Opens what a change to this file reaches; wired by the host. */
  onOpenBlastRadius?: () => void;
  /** Loading flag for the optional graph/git feeds (the sheet streams them in). */
  metricsLoading?: boolean;
  className?: string;
}

function plural(count: number, noun: string): string {
  return `${formatNumber(count)} ${noun}${count === 1 ? "" : "s"}`;
}

/** The headline figures. One that was not measured is left out, not drawn as a dash. */
function symbolStats(data: SymbolDetailData): RibbonStat[] {
  const stats: RibbonStat[] = [];
  if (data.importance_score != null) {
    stats.push({
      label: "Importance",
      value: String(importancePercent(data.importance_score)),
      hint: "How central this symbol is in the code graph, from 0 to 100.",
    });
  }
  if (data.complexity_estimate != null) {
    stats.push({ label: "Complexity", value: String(data.complexity_estimate) });
  }
  if (data.blame_mod_count != null) {
    stats.push({
      label: "Commits in current code",
      value: String(data.blame_mod_count),
      hint: "Distinct commits that wrote this symbol's current lines, by git blame. A commit whose lines were all rewritten since is not counted.",
      sub: data.blame_recent_mod_count != null ? `${data.blame_recent_mod_count} recent` : undefined,
    });
  }
  if (data.blame_median_author_time) {
    const days = Math.max(
      0,
      Math.round((Date.now() / 1000 - data.blame_median_author_time) / 86400),
    );
    stats.push({ label: "Median age", value: `${days}d` });
  }
  if (data.fix_count != null && data.fix_count > 0) {
    // The count is windowed, so its age goes beside it wherever it is known.
    const last = formatRelativeTimeOrNull(data.fix_last_at ?? null, "");
    stats.push({
      label: "Bug fixes",
      value: String(data.fix_count),
      hint: SYMBOL_FIX_TITLE,
      sub: last ? `last ${last}` : "in 6 months",
    });
  }
  return stats;
}

function fileFact(data: SymbolDetailData, fileHref: SymbolDetailBodyProps["fileHref"]): Fact | null {
  if (!fileHref) return null;
  const path = data.identity.file_path;
  const score = data.file_context?.health_score;
  return {
    label: "File",
    value: (
      <>
        <a href={fileHref(path)}>
          <FilePath path={path} mode="full" accent />
        </a>
        {score != null && (
          <span className="ml-2 whitespace-nowrap text-[var(--color-text-tertiary)]">
            code health <span className={scoreTextColor(score)}>{formatScore(score)}</span> out of 10
          </span>
        )}
      </>
    ),
  };
}

function ownerFacts(data: SymbolDetailData): (Fact | null)[] {
  const git = data.git;
  const linePct = data.blame_owner_line_pct;
  const commitPct = git?.primary_owner_commit_pct;
  return [
    data.blame_owner_name
      ? {
          label: "Wrote most of it",
          value: `${data.blame_owner_name}${linePct != null ? `, ${Math.round(linePct * 100)}% of lines` : ""}`,
        }
      : null,
    git?.primary_owner_name
      ? {
          label: "File owner",
          value: `${git.primary_owner_name}${commitPct != null ? `, ${Math.round(commitPct * 100)}% of commits` : ""}`,
        }
      : null,
    git?.recent_owner_name && git.recent_owner_name !== git.primary_owner_name
      ? { label: "File owner, last 90 days", value: git.recent_owner_name }
      : null,
  ];
}

function fileActivityFact(git: SymbolDetailData["git"]): Fact | null {
  if (!git) return null;
  const parts = [
    git.contributor_count != null && plural(git.contributor_count, "contributor"),
    git.commit_count_90d != null && `${plural(git.commit_count_90d, "commit")} in 90 days`,
    git.churn_percentile != null && `churn ${formatTopPercentile(git.churn_percentile)}`,
    git.bus_factor != null && `bus factor ${git.bus_factor}`,
  ].filter(Boolean);
  return parts.length > 0 ? { label: "File history", value: parts.join(", ") } : null;
}

function graphFacts(graph: SymbolDetailData["graph"]): (Fact | null)[] {
  if (!graph) return [];
  const ranked = graph.pagerank_percentile != null || graph.betweenness_percentile != null;
  return [
    graph.community_label ? { label: "Community", value: graph.community_label } : null,
    graph.pagerank_percentile != null
      ? { label: "PageRank", value: `Top ${topPercent(graph.pagerank_percentile)}%` }
      : null,
    graph.betweenness_percentile != null
      ? {
          label: "Betweenness",
          // A symbol added since the last scoring run holds a default, not a rank.
          value:
            graph.betweenness_scored === false
              ? "Not scored yet"
              : `Top ${topPercent(graph.betweenness_percentile)}%`,
        }
      : null,
    ranked ? { label: "Links", value: `${graph.in_degree} in, ${graph.out_degree} out` } : null,
  ];
}

function HeritageSection({ heritage }: { heritage: SymbolDetailData["heritage"] }) {
  const parents = (heritage?.parents ?? []).map((r) => ({
    key: `${r.kind}:${r.parent_id ?? r.parent_name}:${r.line}`,
    name: r.parent_name,
    kind: r.kind,
  }));
  const children = (heritage?.children ?? []).map((r) => ({
    key: `${r.kind}:${r.child_id ?? r.child_name}:${r.line}`,
    name: r.child_name,
    kind: r.kind,
  }));
  return (
    <>
      {[
        { title: "Extends or implements", rows: parents },
        { title: "Extended or implemented by", rows: children },
      ].map(({ title, rows }) =>
        rows.length > 0 ? (
          <DetailSection key={title} title={title}>
            <FoldedList>
              {rows.map((r) => (
                <li key={r.key} className="py-2 text-xs">
                  <span className="font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                    {r.name}
                  </span>{" "}
                  <span className="text-[var(--color-text-tertiary)]">
                    {r.kind.replace(/_/g, " ")}
                  </span>
                </li>
              ))}
            </FoldedList>
          </DetailSection>
        ) : null,
      )}
    </>
  );
}

function CoChangesSection({ data }: { data: SymbolDetailData }) {
  const pairs = data.co_changes ?? [];
  if (pairs.length === 0) return null;
  return (
    <DetailSection title="Files that change with this one">
      <FoldedList>
        {pairs.map((p) => (
          <li key={p.file_path} className="flex items-baseline justify-between gap-4 py-2 text-xs">
            <FilePath path={p.file_path} mode="full" />
            <span className="shrink-0 tabular-nums text-[var(--color-text-tertiary)]">
              {plural(Math.round(p.co_change_count), "time")}
            </span>
          </li>
        ))}
      </FoldedList>
    </DetailSection>
  );
}

function DeadCodeSection({ findings }: { findings: SymbolDetailData["dead_code"] }) {
  if (!findings || findings.length === 0) return null;
  return (
    <DetailSection title="Unused code">
      <FoldedList>
        {findings.map((f) => (
          <li key={f.id} className="py-2 text-xs text-[var(--color-text-secondary)]">
            <span className="text-[var(--color-text-primary)]">{f.kind.replace(/_/g, " ")}</span>
            {": "}
            <span>
              {f.reason}
              {f.lines != null && ` (${plural(f.lines, "line")})`}
            </span>
          </li>
        ))}
      </FoldedList>
    </DetailSection>
  );
}

function DecisionsSection({ decisions }: { decisions: SymbolDetailData["governing_decisions"] }) {
  if (!decisions || decisions.length === 0) return null;
  return (
    <DetailSection title="Governing decisions">
      <FoldedList limit={5}>
        {decisions.map((d) => (
          <li key={d.id} className="flex items-baseline justify-between gap-4 py-2 text-xs">
            <span className="min-w-0 text-[var(--color-text-primary)]">{d.title}</span>
            <span className="shrink-0 text-[var(--color-text-tertiary)]">{d.status}</span>
          </li>
        ))}
      </FoldedList>
    </DetailSection>
  );
}

/**
 * The symbol body both the side sheet and the routed page draw. No routing and
 * no fetching: a block renders only when its feed is present, so the route,
 * whose payload carries no file-level git data, simply has fewer of them.
 */
export function SymbolDetailBody({
  data,
  symbolHref,
  fileHref,
  onOpenBlastRadius,
  metricsLoading,
  className,
}: SymbolDetailBodyProps) {
  const graph = data.graph;

  return (
    <div className={cn("space-y-7", className)}>
      {(data.signature || data.docstring) && (
        <div className="space-y-3">
          {data.signature && (
            <pre className="whitespace-pre-wrap font-mono text-xs leading-relaxed text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
              {data.signature}
            </pre>
          )}
          {data.docstring && (
            <p className="max-w-[75ch] whitespace-pre-wrap text-sm leading-relaxed text-[var(--color-text-secondary)]">
              {data.docstring}
            </p>
          )}
        </div>
      )}

      <StatRibbon stats={symbolStats(data)} />

      {graph &&
        (metricsLoading ? (
          <p role="status" className="text-xs text-[var(--color-text-tertiary)]">
            Loading calls…
          </p>
        ) : (
          <SymbolCallGraph
            callers={graph.callers}
            callees={graph.callees}
            {...(graph.caller_total != null ? { callerTotal: graph.caller_total } : {})}
            {...(graph.callee_total != null ? { calleeTotal: graph.callee_total } : {})}
            {...(graph.relations ? { relations: graph.relations } : {})}
            {...(symbolHref ? { symbolHref } : {})}
          />
        ))}

      <HeritageSection heritage={data.heritage} />

      <FactList
        facts={[
          fileFact(data, fileHref),
          ...ownerFacts(data),
          fileActivityFact(data.git),
          ...graphFacts(graph),
        ]}
      />

      <CoChangesSection data={data} />
      <DeadCodeSection findings={data.dead_code} />
      <DecisionsSection decisions={data.governing_decisions} />

      {onOpenBlastRadius && (
        <button type="button" onClick={onOpenBlastRadius} className={cn("text-xs", ACTION_LINK)}>
          See what a change reaches
        </button>
      )}
    </div>
  );
}
