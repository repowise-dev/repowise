"use client";

import { memo, useMemo } from "react";
import type {
  SymbolBodyCall,
  SymbolRelationGroup,
} from "@repowise-dev/types/symbols";
import { formatNumber } from "../lib/format";
import { originDescriptor } from "../graph/edge-provenance";
import { relationHint, relationLabel } from "../graph/symbol-relations";
import { FilePath } from "../shared/file-path";
import { FoldedList } from "../shared/folded-list";
import { DetailSection } from "../shared/sheet-parts";

interface SymbolCallGraphProps {
  /** `calls` edges only. Heritage and wiring arrive in `relations`. */
  callers: SymbolBodyCall[];
  callees: SymbolBodyCall[];
  /** True edge counts; the row arrays are cut at the server's limit. */
  callerTotal?: number;
  calleeTotal?: number;
  relations?: SymbolRelationGroup<SymbolBodyCall>[];
  symbolHref?: (id: string) => string;
}

/**
 * Memoised because the sheet's wrapper streams several feeds into this
 * subtree. It only helps while the caller keeps the row objects stable, as
 * `symbol-drawer-wrapper.tsx` does.
 */
const CallRow = memo(function CallRow({
  entry,
  href,
}: {
  entry: SymbolBodyCall;
  href: string | undefined;
}) {
  const origin = originDescriptor(entry.resolution_origin);
  const name = "font-mono text-[var(--color-text-primary)] [overflow-wrap:anywhere]";
  return (
    <div className="text-xs" title={origin ? `Resolved because ${origin.because}` : undefined}>
      {href ? (
        <a href={href} className={`${name} hover:underline`}>
          {entry.name}
        </a>
      ) : (
        <span className={name}>{entry.name}</span>
      )}
      {/* Only a guess is marked, and the server decides which links are one. */}
      {entry.guess && (
        <span className="ml-2 text-[var(--color-text-tertiary)]">name match</span>
      )}
      <FilePath
        path={entry.file}
        mode="full"
        className="mt-0.5 block text-[11px] text-[var(--color-text-tertiary)] [&_span]:font-normal"
      />
    </div>
  );
});

/** One kind of link, headed by the server's full count. */
function RelationList({
  label,
  total,
  rows,
  hint,
  symbolHref,
}: {
  label: string;
  total: number;
  rows: SymbolBodyCall[];
  hint?: string | undefined;
  symbolHref?: ((id: string) => string) | undefined;
}) {
  return (
    <DetailSection
      title={
        <>
          <span>{label}</span>{" "}
          <span className="tabular-nums text-[var(--color-text-tertiary)]">
            ({formatNumber(total)})
          </span>
        </>
      }
    >
      {hint && <p className="text-xs text-[var(--color-text-tertiary)]">{hint}</p>}
      {rows.length === 0 ? (
        <p className="text-xs text-[var(--color-text-tertiary)]">None found in the index.</p>
      ) : (
        <FoldedList total={total}>
          {rows.map((row) => (
            <li key={`${row.symbol_id}-${row.edge_type}`} className="py-2">
              <CallRow entry={row} href={symbolHref?.(row.symbol_id)} />
            </li>
          ))}
        </FoldedList>
      )}
    </DetailSection>
  );
}

/**
 * What calls a symbol and what it calls, as two lists. Only `calls` edges
 * reach them: heritage, framework wiring and bare references are listed under
 * their own verb, so a subclass is never presented as a caller.
 */
export function SymbolCallGraph({
  callers,
  callees,
  callerTotal,
  calleeTotal,
  relations,
  symbolHref,
}: SymbolCallGraphProps) {
  // One hint per group, on its first section.
  const sections = useMemo(() => {
    const seen = new Set<string>();
    return (relations ?? []).map((rel) => {
      const first = !seen.has(rel.group);
      seen.add(rel.group);
      return { rel, hint: first ? relationHint(rel.group) : undefined };
    });
  }, [relations]);

  return (
    <div className="grid items-start gap-x-10 gap-y-7 sm:grid-cols-2">
      <RelationList
        label="Called by"
        total={callerTotal ?? callers.length}
        rows={callers}
        symbolHref={symbolHref}
      />
      <RelationList
        label="Calls"
        total={calleeTotal ?? callees.length}
        rows={callees}
        symbolHref={symbolHref}
      />
      {sections.map(({ rel, hint }) => (
        <RelationList
          key={`${rel.direction}-${rel.edge_type}`}
          label={relationLabel(rel.edge_type, rel.direction)}
          total={rel.total}
          rows={rel.rows}
          hint={hint}
          symbolHref={symbolHref}
        />
      ))}
    </div>
  );
}
