"use client";

import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { Input } from "../ui/input";
import { EmptyState } from "../shared/empty-state";
import { CiHint } from "../shared/ci-hint";
import { Segmented } from "../shared/segmented";
import { ResponsiveTable, type ResponsiveColumn } from "../shared/responsive-table";
import { PromptForRowsButton, RowPromptAction } from "../health/row-prompt-action";
import { AGENT_PROMPT_LABEL } from "../health/ai-prompt-action";
import { SeverityMark } from "../health/severity-mark";
import type { Severity } from "../health/tokens";
import { formatDate, formatDateTime, formatNumber } from "../lib/format";
import { FilePath } from "../shared/file-path";
import { securityKindLabel } from "./kind-label";
import { securityLevel, type SecurityLevel } from "./posture";
import type { SecurityFinding } from "@repowise-dev/types";
import { RelativeTime } from "../shared/relative-time";

// One declaration of the wire shape, not a third hand-kept copy: this file's
// local interface had already drifted behind the endpoint, which is how the
// line number went unrendered.
export type { SecurityFinding };

// The scanner's `med` is the shared scale's `medium`. No level maps to
// critical: a pattern match is a lead to confirm, not a proven path to harm.
const MARK: Record<SecurityLevel, Severity> = { high: "high", med: "medium", low: "low" };

/** A finding's severity on the shared scale. */
export function securitySeverity(finding: SecurityFinding): Severity {
  return MARK[securityLevel(finding.severity)];
}

/** A finding's line as shown, with the word that qualifies it: see `FindingLocation`. */
export function findingLine(finding: SecurityFinding): {
  line: number | string | null;
  note: string | null;
} {
  const line = finding.line_number;
  if (line == null) return { line: null, note: "line moved" };
  return finding.line_verified ? { line, note: null } : { line: `~${line}`, note: "unconfirmed" };
}

const LEVEL_RANK: Record<SecurityLevel, number> = { high: 0, med: 1, low: 2 };
const CLASS_RANK = { source: 0, test: 1, docs: 2 } as const;

type SeverityFilter = "all" | SecurityLevel;
const FILTERS: { value: SeverityFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "high", label: "High" },
  { value: "med", label: "Medium" },
  { value: "low", label: "Low" },
];

/**
 * `path:line` for a finding, degrading honestly.
 *
 * The server checks the stored line against the live tree, so there are three
 * states and they must look different: a confirmed line, a line it could not
 * confirm (prefixed `~`, never presented as fact), and no line at all when the
 * flagged code has moved away entirely. A wrong line here sends the reader to
 * innocent code looking authoritative, which is worse than showing none.
 *
 * The path is the row's name: its file name never clips.
 */
function FindingLocation({ finding }: { finding: SecurityFinding }) {
  const { line, note } = findingLine(finding);
  // Tests and docs are labelled, never headlined: shipped code ranks first.
  const where = finding.path_class ?? "source";
  const tag =
    where === "source" ? null : (
      <span className="ml-1.5 font-sans text-2xs text-[var(--color-text-tertiary)]">{where}</span>
    );

  // Every state carries words, not just a colour: a line the server could
  // not confirm is marked `~` and named, and a line that moved away is named.
  // The file name leads; the directory clips before it, and the tooltip and
  // accessible name keep the whole `path:line`.
  return (
    <span className="flex min-w-[14rem] max-w-[24rem] items-baseline text-[var(--color-text-primary)]">
      <FilePath
        path={finding.file_path}
        line={line}
        fold
        className="min-w-0"
      />
      {note ? (
        <span className="ml-1.5 shrink-0 font-sans text-2xs text-[var(--color-text-tertiary)]">
          ({note})
        </span>
      ) : null}
      {tag ? <span className="shrink-0">{tag}</span> : null}
    </span>
  );
}

/** When the introducing commit landed. A working-tree finding has none, hence the dash. */
const committedColumn: ResponsiveColumn<SecurityFinding> = {
  key: "commit_at",
  header: "Committed",
  headerClassName: "w-28",
  priority: 3,
  render: (f) => (
    <span
      className="text-xs tabular-nums text-[var(--color-text-tertiary)]"
      title={f.commit_at ? formatDateTime(f.commit_at) : undefined}
    >
      <RelativeTime date={f.commit_at} fallback="—" />
    </span>
  ),
};

export interface SecurityFindingsTableProps {
  findings: SecurityFinding[];
  onSelect?: (finding: SecurityFinding) => void;
  /**
   * When set, each row leads with an agent-prompt action that calls this:
   * the row's primary verb, since fixes happen through the reader's agent.
   */
  onGeneratePrompt?: (finding: SecurityFinding) => void;
  /** The prompt action's label. */
  promptLabel?: string;
  /** One prompt over every finding the current filters show. */
  onGenerateBatchPrompt?: (findings: SecurityFinding[]) => void;
  /** The batch action's label for `n` findings. */
  batchPromptLabel?: (count: number) => string;
}

export function SecurityFindingsTable({
  findings,
  onSelect,
  onGeneratePrompt,
  promptLabel = AGENT_PROMPT_LABEL,
  onGenerateBatchPrompt,
  batchPromptLabel,
}: SecurityFindingsTableProps) {
  const [q, setQ] = useState("");
  const [sev, setSev] = useState<SeverityFilter>("all");

  // Options and counts come from the unfiltered list, so picking one level
  // never hides the others.
  const options = useMemo(() => {
    const c: Record<SeverityFilter, number> = { all: findings.length, high: 0, med: 0, low: 0 };
    for (const f of findings) c[securityLevel(f.severity)] += 1;
    return FILTERS.map((o) => ({ ...o, count: formatNumber(c[o.value]) }));
  }, [findings]);

  const filtered = useMemo(() => {
    let items = findings;
    if (sev !== "all") items = items.filter((f) => securityLevel(f.severity) === sev);
    if (q) {
      const needle = q.toLowerCase();
      items = items.filter((f) =>
        [f.file_path, f.kind, securityKindLabel(f.kind), f.snippet ?? ""].some((text) =>
          text.toLowerCase().includes(needle),
        ),
      );
    }
    // What to do first: shipped source before tests before docs, then severity.
    return [...items].sort(
      (a, b) =>
        CLASS_RANK[a.path_class ?? "source"] - CLASS_RANK[b.path_class ?? "source"] ||
        LEVEL_RANK[securityLevel(a.severity)] - LEVEL_RANK[securityLevel(b.severity)],
    );
  }, [findings, q, sev]);

  // Only history findings carry an introducing commit: with none, the column is dashes
  // that push the row's action past the edge.
  const dated = useMemo(() => findings.some((f) => f.commit_at), [findings]);

  const columns = useMemo(() => {
    const cols: ResponsiveColumn<SecurityFinding>[] = [
      {
        key: "severity",
        header: "Severity",
        headerClassName: "w-24",
        render: (f) => <SeverityMark severity={securitySeverity(f)} />,
      },
      {
        key: "file_path",
        header: "File",
        render: (f) => <FindingLocation finding={f} />,
      },
      {
        key: "kind",
        header: "Kind",
        headerClassName: "w-40",
        // The raw kind is what `security.ignore_kinds` takes, so it stays on hover.
        render: (f) => (
          <span className="text-xs text-[var(--color-text-secondary)]" title={f.kind}>
            {securityKindLabel(f.kind)}
          </span>
        ),
      },
      {
        key: "snippet",
        header: "Snippet",
        priority: 2,
        render: (f) => (
          <span
            className="block max-w-[240px] truncate font-mono text-xs text-[var(--color-text-tertiary)]"
            title={f.snippet ?? ""}
          >
            {f.snippet || "—"}
          </span>
        ),
      },
      ...(dated ? [committedColumn] : []),
      {
        key: "detected_at",
        header: "Detected",
        headerClassName: "w-28",
        priority: 3,
        render: (f) => (
          <span className="whitespace-nowrap text-xs tabular-nums text-[var(--color-text-tertiary)]">
            {formatDate(f.detected_at)}
          </span>
        ),
      },
    ];
    if (onGeneratePrompt) {
      cols.push({
        key: "actions",
        header: "",
        render: (f) => (
          <RowPromptAction label={promptLabel} subject={f.file_path} onClick={() => onGeneratePrompt(f)} />
        ),
      });
    }
    return cols;
  }, [dated, onGeneratePrompt, promptLabel]);

  if (findings.length === 0) {
    return (
      <div className="flex flex-col items-center gap-2">
        {/* A findings list was handed over, so the scan ran: zero is a clean result. */}
        <EmptyState
          tone="positive"
          title="No security findings at this commit"
          description="The pattern scan checked this repository and found nothing to flag."
        />
        <CiHint command="repowise security check" checks="what each change adds" />
      </div>
    );
  }

  const clear = () => {
    setQ("");
    setSev("all");
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full sm:w-72">
          <Search
            aria-hidden
            className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--color-text-tertiary)]"
          />
          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search file, kind, or snippet…"
            aria-label="Search findings"
            className="h-8 w-full pl-8 text-xs"
          />
        </div>
        <Segmented label="Severity" value={sev} onChange={setSev} options={options} />
        {onGenerateBatchPrompt && (
          <PromptForRowsButton
            count={filtered.length}
            onClick={() => onGenerateBatchPrompt(filtered)}
            {...(batchPromptLabel ? { label: batchPromptLabel } : {})}
            className="sm:ml-auto"
          />
        )}
      </div>

      {/* Scrolls sideways inside its own frame on a phone rather than
          stacking: the path column keeps a readable minimum width. Windowed,
          because the list is open by default and can hold 500 rows. */}
      <ResponsiveTable
        columns={columns}
        rows={filtered}
        rowKey={(f) => String(f.id)}
        caption="Security findings"
        {...(onSelect ? { onRowClick: onSelect } : {})}
        virtualize={{}}
        empty={
          <EmptyState
            tone="filtered"
            title="No findings match these filters"
            action={{ label: "Clear filters", onClick: clear }}
          />
        }
      />
    </div>
  );
}
