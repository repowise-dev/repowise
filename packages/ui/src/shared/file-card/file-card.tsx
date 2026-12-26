import type { ReactNode } from "react";
import { SeverityMark } from "../../health/severity-mark";
import { AiPromptButton } from "../../health/ai-prompt-button";
import { AGENT_PROMPT_LABEL } from "../../health/ai-prompt-action";
import { cn } from "../../lib/cn";
import { formatLOC, formatNumber, formatTopPercentile } from "../../lib/format";
import { summarizeFixHistory } from "../../lib/fix-history";
import { Button } from "../../ui/button";
import { FactList, type Fact } from "../fact-list";
import { FoldedList } from "../folded-list";
import { withInlineCode } from "../inline-code";
import { ACTION_LINK } from "../link-styles";
import { DetailSection } from "../sheet-parts";
import type { FileCardData, FileCardFinding, FileCardLinks } from "./types";

export interface FileCardProps {
  data: FileCardData;
  links?: FileCardLinks | undefined;
  /** Opens a prompt for this file. When given it is the card's main action. */
  onCopyPrompt?: (() => void) | undefined;
  className?: string;
}

const LINKS: { key: keyof FileCardLinks; label: string }[] = [
  { key: "graph", label: "Graph" },
  { key: "docs", label: "Docs" },
  { key: "symbols", label: "Symbols" },
  { key: "blastRadius", label: "Blast radius" },
  { key: "decisions", label: "Decisions" },
  { key: "deadCode", label: "Dead code" },
  { key: "security", label: "Security" },
];

function count(n: number, noun: string): string {
  return `${formatNumber(n)} ${noun}${n === 1 ? "" : "s"}`;
}

/** The finding that opened the card: what it is, where, and the line it matched. */
function Finding({ finding }: { finding: FileCardFinding }) {
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <SeverityMark severity={finding.severity} />
        <h2 className="text-sm font-semibold text-[var(--color-text-primary)]">{finding.label}</h2>
        {(finding.line != null || finding.note) && (
          <span className="text-xs tabular-nums text-[var(--color-text-tertiary)]">
            {[finding.line != null && `line ${finding.line}`, finding.note]
              .filter(Boolean)
              .join(", ")}
          </span>
        )}
      </div>
      {finding.snippet && (
        <pre className="whitespace-pre-wrap border-l border-[var(--color-border-hover)] pl-3 font-mono text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
          {finding.snippet}
        </pre>
      )}
    </section>
  );
}

function gitFacts(git: FileCardData["git"]): (Fact | null)[] {
  if (!git) return [];
  const fix = summarizeFixHistory(git.prior_defect_count, git.last_fix_at, git.bug_magnet);
  const hasLines = git.lines_added_90d !== undefined || git.lines_deleted_90d !== undefined;
  return [
    git.commit_count_90d !== undefined
      ? { label: "Commits, last 90 days", value: formatNumber(git.commit_count_90d) }
      : null,
    hasLines
      ? {
          label: "Lines changed, last 90 days",
          value: `+${formatLOC(git.lines_added_90d ?? 0)} / -${formatLOC(git.lines_deleted_90d ?? 0)}`,
        }
      : null,
    git.churn_percentile !== undefined
      ? { label: "Churn", value: `${formatTopPercentile(git.churn_percentile)} of files` }
      : null,
    git.is_hotspot ? { label: "Hotspot", value: "Yes" } : null,
    git.temporal_hotspot_score != null
      ? { label: "Trend score", value: git.temporal_hotspot_score.toFixed(2) }
      : null,
    fix ? { label: "Bug fixes", value: fix.label } : null,
    git.primary_owner ? { label: "Owner", value: git.primary_owner } : null,
    git.bus_factor !== undefined
      ? { label: "Bus factor", value: formatNumber(git.bus_factor) }
      : null,
  ];
}

function docsFact(docs: FileCardData["docs"]): Fact | null {
  if (!docs) return null;
  const words = [
    docs.freshness_pct !== undefined && `${Math.round(docs.freshness_pct)}% fresh`,
    docs.last_updated && `updated ${docs.last_updated}`,
  ].filter(Boolean);
  let value: ReactNode = docs.has_doc ? words.join(", ") || "Written" : "None yet";
  if (docs.has_doc && docs.doc_url) {
    value = (
      <a href={docs.doc_url} className={ACTION_LINK}>
        {value}
      </a>
    );
  }
  return { label: "Documentation", value };
}

function findingFacts({ deadCode, security }: FileCardData): (Fact | null)[] {
  const lines = deadCode?.reclaimable_lines;
  return [
    deadCode && deadCode.findings_count > 0
      ? {
          label: "Dead code",
          value: `${count(deadCode.findings_count, "finding")}${lines !== undefined ? `, ${formatLOC(lines)} lines` : ""}`,
        }
      : null,
    security && security.findings_count > 0
      ? {
          label: "Security",
          value: `${count(security.findings_count, "finding")}${security.critical_count ? `, ${security.critical_count} critical` : ""}`,
        }
      : null,
  ];
}

/** The one main action, with the file's own page beside it. */
function CardActions({
  fileHref,
  onCopyPrompt,
}: {
  fileHref: string | undefined;
  onCopyPrompt: (() => void) | undefined;
}) {
  if (!onCopyPrompt && !fileHref) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
      {onCopyPrompt && <AiPromptButton label={AGENT_PROMPT_LABEL} onClick={onCopyPrompt} />}
      {fileHref &&
        (onCopyPrompt ? (
          <a href={fileHref} className={ACTION_LINK}>
            Open file page
          </a>
        ) : (
          <Button asChild size="sm" variant="outline">
            <a href={fileHref}>Open file page</a>
          </Button>
        ))}
    </div>
  );
}

function CardSymbols({ symbols }: { symbols: FileCardData["symbols"] }) {
  if (!symbols || symbols.total === 0) return null;
  return (
    <DetailSection title={count(symbols.total, "symbol")}>
      {symbols.top && symbols.top.length > 0 && (
        <FoldedList limit={5} total={symbols.total}>
          {symbols.top.map((s) => (
            <li key={s.id} className="flex items-baseline justify-between gap-4 py-2 text-xs">
              <span className="min-w-0 font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]">
                {s.name}
              </span>
              {s.kind && (
                <span className="shrink-0 text-[var(--color-text-tertiary)]">{s.kind}</span>
              )}
            </li>
          ))}
        </FoldedList>
      )}
    </DetailSection>
  );
}

function CardDecisions({ decisions }: { decisions: FileCardData["decisions"] }) {
  if (!decisions || decisions.count === 0) return null;
  return (
    <DetailSection title={count(decisions.count, "decision")}>
      {decisions.titles && decisions.titles.length > 0 && (
        <FoldedList limit={5} total={decisions.count}>
          {decisions.titles.map((title, i) => (
            <li key={i} className="py-2 text-xs text-[var(--color-text-primary)]">
              {title}
            </li>
          ))}
        </FoldedList>
      )}
    </DetailSection>
  );
}

/** One file at a glance: what brought the reader here, one action, then plain facts. */
export function FileCard({ data, links, onCopyPrompt, className }: FileCardProps) {
  const elsewhere = LINKS.filter(({ key }) => links?.[key]);

  return (
    <div className={cn("space-y-5", className)}>
      {data.finding && <Finding finding={data.finding} />}
      {data.summary && (
        <p className="text-sm leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          {withInlineCode(data.summary)}
        </p>
      )}

      <CardActions fileHref={links?.file} onCopyPrompt={onCopyPrompt} />

      <FactList
        facts={[
          data.language ? { label: "Language", value: data.language } : null,
          ...gitFacts(data.git),
          docsFact(data.docs),
          ...findingFacts(data),
        ]}
      />

      <CardSymbols symbols={data.symbols} />
      <CardDecisions decisions={data.decisions} />

      {elsewhere.length > 0 && (
        <nav aria-label="This file elsewhere" className="flex flex-wrap gap-x-4 gap-y-2 text-xs">
          {elsewhere.map(({ key, label }) => (
            <a key={key} href={links?.[key]} className={ACTION_LINK}>
              {label}
            </a>
          ))}
        </nav>
      )}
    </div>
  );
}
