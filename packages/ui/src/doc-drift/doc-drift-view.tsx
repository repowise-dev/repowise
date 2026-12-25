"use client";

/**
 * Documentation drift view: a count with what it covers, one filter, then the
 * findings grouped by document.
 *
 * Three things this view must not do, each of which is an easy and specific
 * lie:
 *
 * - Report an unfilled store as a clean repository. The engine answers with a
 *   cause instead of an empty list, and that cause is rendered here rather
 *   than pre-gated by each host, so the wording cannot fork.
 * - Show a count without its basis. Most references in a real tree are
 *   uncheckable by design, so a bare figure claims a coverage this detector
 *   does not have. The lede says so in prose, not in a footnote.
 * - Read as a list of broken code files. A finding is filed against the
 *   *document*, which is why the document leads every group.
 *
 * The filter is the kind of reference. Documents are already the grouping, and
 * nearly every real finding is near-certain, so a confidence filter would
 * change nothing; the few weaker ones say so on their row.
 *
 * Presentation and orchestration only: the host injects fetching and links
 * through a {@link DocDriftAdapter}, so web and hosted render one source.
 */

import { useRef, useState } from "react";
import useSWR from "swr";
import {
  DOC_DRIFT_CONFIDENCE,
  type DocDriftFinding,
  type DocDriftResponse,
} from "@repowise-dev/types/doc-drift";

import { Skeleton } from "../ui/skeleton";
import { ApiError } from "../shared/api-error";
import { CleanState, type CleanStateCopy } from "../shared/clean-state";
import { CiHint } from "../shared/ci-hint";
import { toFriendlyMessage } from "../lib/errors";
import { formatNumber } from "../lib/format";

import { AiPromptModal, fileChatContext } from "../health/ai-prompt-modal";
import { buildDocDriftAiPrompt } from "../health/ai-prompt-builder";

import { DocDriftLede } from "./doc-drift-lede";
import { DriftFindingsTable } from "./drift-findings-table";
import { DocDriftUnavailableState } from "./doc-drift-unavailable";
import { DocDriftDetailPanel } from "./doc-drift-detail-panel";
import { DEFAULT_DOC_DRIFT_LABELS, kindOption, type DocDriftLabels } from "./doc-drift-labels";
import { DriftName } from "./finding-sentence";
import { FixWithAi } from "./fix-with-ai";
import { QUIET_LINK } from "./router-anchor";
import type { DocDriftAdapter } from "./doc-drift-adapter";

/**
 * Server ceiling for one page of findings. Reaching it means the list shows a
 * slice, and the lede says so rather than letting the slice read as the repo.
 */
const FINDINGS_LIMIT = 500;

/**
 * One document's slice, for a host whose server ignores `document` and answers
 * for the whole repository. A server that honours it is passed through, so its
 * own summary stands.
 */
function narrowTo(document: string, data: DocDriftResponse): DocDriftResponse {
  const rows = data.findings.filter((f) => !document || f.file_path === document);
  if (!data.summary || rows.length === data.findings.length) return data;
  const byKind: Record<string, number> = {};
  for (const f of rows) byKind[f.kind] = (byKind[f.kind] ?? 0) + 1;
  return {
    ...data,
    findings: rows,
    summary: {
      ...data.summary,
      findings_total: rows.length,
      documents: rows.length > 0 ? 1 : 0,
      by_kind: byKind,
      new_since_last_update: rows.filter((f) => f.is_new).length,
    },
  };
}

/** Kinds with their counts, most first. */
function countKinds(all: DocDriftResponse): [string, number][] {
  return Object.entries(all.summary?.by_kind ?? {})
    .filter(([, count]) => count > 0)
    .sort((a, b) => b[1] - a[1]);
}

export function DocDriftView({
  adapter,
  renderError,
  renderLoading,
  initialDocument,
  clean: cleanCopy,
  labels,
}: {
  adapter: DocDriftAdapter;
  /** The clean state's copy, for a host that translates it. */
  clean?: CleanStateCopy | undefined;
  /** Every other string, for the same. Omitted keys keep the English. */
  labels?: Partial<DocDriftLabels> | undefined;
  /** Open narrowed to one document, e.g. from a `?document=` deep link. */
  initialDocument?: string | undefined;
  /** Host-specific failure card — an auth toast, a permissions notice. */
  renderError?: (error: unknown, retry: () => void) => React.ReactNode;
  /** Host-specific skeleton, for a shell that has its own loading language. */
  renderLoading?: () => React.ReactNode;
}) {
  const l = { ...DEFAULT_DOC_DRIFT_LABELS, ...labels };
  /** Both narrow the summary too, server-side, so the count and the rows
   *  always describe one population. */
  const [kind, setKind] = useState<string>("");
  const [document, setDocument] = useState<string>(initialDocument ?? "");
  const root = useRef<HTMLDivElement>(null);
  /** The finding the detail panel is describing. */
  const [selected, setSelected] = useState<DocDriftFinding | null>(null);
  /** The findings handed to the prompt modal; null when it is closed. */
  const [promptFindings, setPromptFindings] = useState<DocDriftFinding[] | null>(
    null,
  );

  const query = {
    min_confidence: DOC_DRIFT_CONFIDENCE.MEDIUM,
    limit: FINDINGS_LIMIT,
    ...(document ? { document } : {}),
  };
  const keyFor = (k: string) =>
    `doc-drift:${adapter.cacheKey}:${DOC_DRIFT_CONFIDENCE.MEDIUM}:${k}${document ? `:${document}` : ""}`;
  const key = keyFor(kind);
  const { data, isLoading, error, mutate } = useSWR<DocDriftResponse>(
    key,
    () => adapter.listFindings({ ...query, ...(kind ? { kind } : {}) }),
    { revalidateOnFocus: false, keepPreviousData: true },
  );

  // The options come from the same query without the kind, so choosing one
  // never erases the others. Unfiltered, that is the key above and SWR serves
  // both from one request.
  const { data: allKinds } = useSWR<DocDriftResponse>(
    kind ? keyFor("") : null,
    () => adapter.listFindings(query),
    { revalidateOnFocus: false },
  );

  const retry = () => void mutate();

  if (error && !data) {
    return (
      <>
        {renderError?.(error, retry) ?? (
          <ApiError
            title={l.loadError}
            message={toFriendlyMessage(error)}
            onRetry={retry}
            retryLabel={l.retry}
          />
        )}
      </>
    );
  }

  if (isLoading && !data) {
    return <>{renderLoading?.() ?? <DocDriftSkeleton />}</>;
  }

  if (!data) return null;

  // The refusal outranks everything below it: with no summary there is no
  // honest figure to lead with, and an empty list here would be the exact
  // false clean the cause exists to prevent.
  if (data.unavailable) {
    // With a retry: nothing revalidates on focus, so a transient read failure
    // would otherwise strand the tab until a full page reload.
    return (
      <DocDriftUnavailableState
        reason={data.unavailable}
        titleAs="h2"
        onRetry={retry}
        labels={l}
      />
    );
  }

  const summary = data.summary;
  if (!summary) return null;

  if (summary.findings_total === 0 && !kind && !document) {
    return (
      <div className="flex flex-col items-center gap-2">
        <CleanState
          titleAs="h2"
          title={cleanCopy?.title ?? "No documentation drift found"}
          description={
            cleanCopy?.description ??
            "Everything the check could follow in the documents still exists. It runs again on each update."
          }
        />
        <CiHint command="repowise doc-drift --check" checks="the references in the docs it can follow" />
      </div>
    );
  }

  const { findings, summary: shown } = narrowTo(document, data);
  // Of the whole answer: past the cap, a host that ignores `document` may be
  // holding back some of this document's rows, even all of them.
  const truncated = data.findings_emitted < summary.findings_total;
  const showAll = () => {
    setKind("");
    setDocument("");
    // The control that was pressed goes away; keep the keyboard on the page.
    root.current?.focus();
  };
  const onlyDocument = document ? l.onlyDocument(<DriftName small>{document}</DriftName>) : null;

  return (
    <div ref={root} tabIndex={-1} className="flex max-w-[60rem] flex-col gap-6 outline-none">
      {findings.length > 0 && (
        <DocDriftLede
          summary={shown ?? summary}
          shownCount={data.findings_emitted}
          total={summary.findings_total}
          truncated={truncated}
          labels={l}
        />
      )}

      {error ? (
        // Over rows we already hold: say so, but keep them.
        <ApiError
          size="compact"
          title={l.refreshError}
          message={`${toFriendlyMessage(error)} ${l.staleRows}`}
          onRetry={retry}
          retryLabel={l.retry}
        />
      ) : null}

      <div className="flex flex-col gap-3">
        {findings.length > 0 && (
          <div className="flex min-h-8 flex-wrap items-center gap-x-4 gap-y-2">
            {document ? (
              <p className="text-xs leading-relaxed text-[var(--color-text-secondary)]">
                {onlyDocument}{" "}
                <button type="button" onClick={showAll} className={QUIET_LINK}>
                  {l.showAll}
                </button>
              </p>
            ) : null}
            <KindFilter
              value={kind}
              onChange={setKind}
              kinds={countKinds(narrowTo(document, allKinds ?? data))}
              labels={l}
            />
            <FixWithAi
              label={l.fixAll}
              onClick={() => setPromptFindings(findings)}
              className="ml-auto"
            />
          </div>
        )}
        <DriftFindingsTable
          findings={findings}
          onSelect={setSelected}
          onPrompt={(finding) => setPromptFindings([finding])}
          selectedId={selected?.id ?? null}
          onClearFilters={showAll}
          emptyScope={
            <>
              {onlyDocument}
              {truncated ? ` ${l.showing(data.findings_emitted, summary.findings_total)}` : null}
            </>
          }
          labels={l}
        />
      </div>

      <DocDriftDetailPanel
        finding={selected}
        onOpenChange={(open) => !open && setSelected(null)}
        documentHref={adapter.documentHref}
        onPrompt={(finding) => setPromptFindings([finding])}
        navigate={adapter.navigate}
        basis={l.caution}
        labels={l}
      />

      <AiPromptModal
        open={promptFindings !== null}
        onOpenChange={(open) => !open && setPromptFindings(null)}
        title={l.promptTitle}
        description={l.promptDescription}
        filePath={
          promptFindings?.length === 1
            ? `${promptFindings[0]!.file_path}:${promptFindings[0]!.line_number}`
            : null
        }
        chatContext={
          promptFindings?.length === 1 ? fileChatContext(promptFindings[0]!.file_path) : undefined
        }
        getPrompt={
          promptFindings
            ? (flavor) =>
                buildDocDriftAiPrompt({
                  findings: promptFindings,
                  flavor,
                  basis: summary.findings_basis,
                })
            : null
        }
      />
    </div>
  );
}

/** Nothing to choose between, no control; a chosen kind can always be cleared. */
function KindFilter({
  value,
  onChange,
  kinds,
  labels: l,
}: {
  value: string;
  onChange: (value: string) => void;
  kinds: [string, number][];
  labels: DocDriftLabels;
}) {
  if (kinds.length < 2 && !value) return null;
  const total = kinds.reduce((sum, [, count]) => sum + count, 0);
  const known = kinds.some(([k]) => k === value);
  return (
    <select
      aria-label={l.kindFilter}
      className="h-8 rounded-md border border-[var(--color-border-default)] bg-transparent px-2 text-xs text-[var(--color-text-secondary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] [&>option]:bg-[var(--color-bg-surface)]"
      value={value}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">
        {l.allKinds} ({formatNumber(total)})
      </option>
      {value && !known ? <option value={value}>{kindOption(l, value)}</option> : null}
      {kinds.map(([kind, count]) => (
        <option key={kind} value={kind}>
          {kindOption(l, kind)} ({formatNumber(count)})
        </option>
      ))}
    </select>
  );
}

function DocDriftSkeleton() {
  return (
    <div className="flex max-w-[60rem] flex-col gap-6">
      <div className="flex flex-col gap-3">
        <Skeleton className="h-7 w-full max-w-[34ch]" />
        <Skeleton className="h-5 w-full max-w-[62ch]" />
      </div>
      {[3, 2].map((rows) => (
        <div key={rows} className="flex flex-col gap-3 border-t border-[var(--color-border-default)] pt-5">
          <Skeleton className="h-4 w-64 max-w-full" />
          {Array.from({ length: rows }, (_, i) => (
            <Skeleton key={i} className="h-5 w-full" />
          ))}
        </div>
      ))}
    </div>
  );
}
