"use client";

import { fileEntityPath, symbolEntityPath } from "../shared/entity/routes";
import { EntityHeader } from "../shared/entity";
import { FilePath } from "../shared/file-path";
import type { BreadcrumbSegment } from "../shared/breadcrumb";
import type {
  SymbolDetailData,
  SymbolDetailResponse,
} from "@repowise-dev/types/symbols";
import { AskAboutThis } from "../chat/ask-about-this";
import { SymbolDetailBody } from "./symbol-detail-body";
import { symbolWords } from "./symbol-words";
import { toSymbolBodyCall, toSymbolBodyRelations } from "./normalize-calls";

export interface SymbolPageProps {
  data: SymbolDetailResponse;
  repoId: string;
  linkPrefix?: string;
  breadcrumb?: BreadcrumbSegment[];
  LinkComponent?: React.ElementType<{
    href: string;
    className?: string;
    children: React.ReactNode;
  }>;
  onOpenBlastRadius?: () => void;
}

/**
 * The route's `SymbolDetailResponse` as the unified `SymbolDetailData`; the
 * sheet's wrapper maps its own feeds into the same shape. Feeds the route does
 * not carry (file git data, heritage, percentiles) stay undefined, and the
 * body leaves those blocks out.
 */
export function normalizeSymbolDetailResponse(
  data: SymbolDetailResponse,
): SymbolDetailData {
  const s = data.symbol;
  return {
    identity: {
      name: s.name,
      qualified_name: s.qualified_name,
      kind: s.kind,
      visibility: s.visibility,
      language: s.language,
      is_async: s.is_async,
      file_path: s.file_path,
      start_line: s.start_line,
      parent_name: s.parent_name,
      file_is_hotspot: s.file_is_hotspot ?? null,
    },
    signature: s.signature,
    docstring: s.docstring,
    importance_score: s.importance_score ?? null,
    complexity_estimate: s.complexity_estimate,
    blame_mod_count: s.blame_mod_count ?? null,
    blame_recent_mod_count: s.blame_recent_mod_count ?? null,
    blame_median_author_time: s.blame_median_author_time ?? null,
    blame_owner_name: s.blame_owner_name ?? null,
    blame_owner_line_pct: s.blame_owner_line_pct ?? null,
    fix_count: data.fix_count ?? null,
    fix_last_at: data.fix_last_at ?? null,
    graph: {
      in_degree: data.graph.in_degree,
      out_degree: data.graph.out_degree,
      callers: data.graph.callers.map(toSymbolBodyCall),
      callees: data.graph.callees.map(toSymbolBodyCall),
      caller_total: data.graph.caller_total ?? data.graph.callers.length,
      callee_total: data.graph.callee_total ?? data.graph.callees.length,
      ...(data.graph.relations
        ? { relations: toSymbolBodyRelations(data.graph.relations) ?? [] }
        : {}),
    },
    governing_decisions: data.governing_decisions,
    file_context: {
      health_score: data.file_context.health_score,
      language: data.file_context.language,
    },
  };
}

/** The routed symbol page: the shared heading over the shared {@link SymbolDetailBody}. */
export function SymbolPage({
  data,
  repoId,
  linkPrefix,
  breadcrumb,
  LinkComponent,
  onOpenBlastRadius,
}: SymbolPageProps) {
  const prefix = linkPrefix ?? `/repos/${repoId}`;
  const s = data.symbol;
  const name = s.qualified_name || s.name;

  return (
    <div className="space-y-6">
      <div className="space-y-3">
        <EntityHeader
          eyebrow="SYMBOL"
          breadcrumb={breadcrumb}
          identity={s.name}
          actions={
            <AskAboutThis
              context={{
                kind: "symbol",
                label: name,
                target: s.symbol_id,
                targetKind: "symbol",
              }}
              question={`What does ${name} do, who calls it, and what should tests protect?`}
              label={`Ask about ${s.name}`}
              className="self-center"
            />
          }
          {...(LinkComponent ? { LinkComponent } : {})}
        />
        <p className="text-xs text-[var(--color-text-secondary)]">
          {symbolWords({ ...s, fix_count: data.fix_count, fix_last_at: data.fix_last_at })}
        </p>
        <a href={fileEntityPath(prefix, s.file_path)} className="block text-xs">
          <FilePath path={s.file_path} line={s.start_line} mode="full" accent />
        </a>
        {!s.docstring?.trim() && (
          <p className="text-sm text-[var(--color-text-secondary)]">
            {`This ${s.kind.replace(/_/g, " ")} has no docstring yet.`}
          </p>
        )}
      </div>

      <SymbolDetailBody
        data={normalizeSymbolDetailResponse(data)}
        symbolHref={(symId) => symbolEntityPath(prefix, symId)}
        {...(onOpenBlastRadius ? { onOpenBlastRadius } : {})}
      />
    </div>
  );
}
