"use client";

import { memo } from "react";
import type { CouplingAreaPair, CouplingAreasResponse } from "@repowise-dev/types/coupling";
import { PromptForRowsButton, RowPromptAction } from "../health/row-prompt-action";
import { CleanState } from "../shared/clean-state";
import { SlashBreaks } from "../shared/file-path";
import { PageLede } from "../shared/page-lede";
import type { AreaCouplingCopy } from "./area-copy";
import { areaLabel, type AreaPairRef } from "./area-view-state";
import { formatDate, formatNumber } from "../lib/format";

/**
 * The row's reading in plain figures; the group heading says whether the two
 * areas have a dependency between them.
 */
function PairReading({ pair, copy }: { pair: CouplingAreaPair; copy: AreaCouplingCopy }) {
  const pct = Math.round(pair.unexplained_share * 100);
  return (
    <span className="flex min-w-0 flex-col items-start gap-1 sm:items-end">
      <span className="text-xs tabular-nums sm:whitespace-nowrap text-[var(--color-text-secondary)]">
        {pair.unexplained_pairs > 0 ? copy.unexplained(pair.unexplained_pairs, pct) : copy.allExplained}
      </span>
      <span aria-hidden className="block h-1 w-24 overflow-hidden rounded-full bg-[var(--color-bg-elevated)]">
        <span className="block h-full" style={{ width: `${pct}%`, background: "var(--color-text-tertiary)" }} />
      </span>
    </span>
  );
}

interface RowProps {
  pair: CouplingAreaPair;
  copy: AreaCouplingCopy;
  onOpen: (pair: AreaPairRef) => void;
  onPrompt: (pairs: CouplingAreaPair[]) => void;
}

const AreaPairRow = memo(function AreaPairRow({ pair, copy, onOpen, onPrompt }: RowProps) {
  const name = `${areaLabel(pair.source, copy.rootLabel)} ↔ ${areaLabel(pair.target, copy.rootLabel)}`;
  const meta = [
    copy.filePairs(pair.pairs),
    copy.coChanges(pair.co_changes),
    pair.last_co_change ? copy.lastTogether(formatDate(pair.last_co_change)) : null,
  ].filter(Boolean);
  return (
    // The button covers the row, so the reading ends every row at one edge and the
    // prompt, which shows on hover, stands before it.
    <li className="group/row relative flex flex-col gap-2 border-b border-[var(--color-border-default)] px-1 py-4 last:border-b-0 hover:bg-[var(--color-bg-elevated)] sm:flex-row sm:items-center sm:gap-4">
      <button
        type="button"
        onClick={() => onOpen({ source: pair.source, target: pair.target })}
        className="flex min-w-0 flex-1 flex-col gap-1 text-left after:absolute after:inset-0 focus-visible:outline-none focus-visible:after:outline focus-visible:after:outline-2 focus-visible:after:outline-[var(--color-focus-ring)]"
      >
        <span className="font-mono text-[15px] text-[var(--color-text-primary)] group-hover/row:underline underline-offset-2 [overflow-wrap:anywhere]">
          <SlashBreaks text={name} />
        </span>
        <span className="text-xs tabular-nums text-[var(--color-text-secondary)]">
          {meta.join(" · ")}
        </span>
      </button>
      {pair.hidden && (
        <RowPromptAction
          label={copy.promptLabel}
          subject={name}
          onClick={() => onPrompt([pair])}
          className="relative z-10 order-last self-start sm:order-none sm:self-center"
        />
      )}
      <PairReading pair={pair} copy={copy} />
    </li>
  );
});

export interface CouplingAreaPairListProps {
  data: CouplingAreasResponse;
  copy: AreaCouplingCopy;
  testsIncluded: boolean;
  onOpen: (pair: AreaPairRef) => void;
  onPrompt: (pairs: CouplingAreaPair[]) => void;
  /** Rendered beside the "showing" line: the escape to every file pair, a workspace link. */
  footer?: React.ReactNode;
}

/** The lede: hidden pairs when there are any, else a clean or an unchecked state. */
function Lede({
  data,
  copy,
  testsIncluded,
  hiddenRows,
  onPrompt,
}: Omit<CouplingAreaPairListProps, "onOpen" | "footer"> & { hiddenRows: CouplingAreaPair[] }) {
  const { totals, depth } = data;
  const hidden = totals.hidden_area_pairs;
  if (hidden > 0) {
    return (
      <PageLede
        label={copy.ledeLabel}
        value={formatNumber(hidden)}
        unit={copy.ledeUnit(hidden)}
        action={
          <PromptForRowsButton
            count={hiddenRows.length}
            label={copy.bulkPromptLabel}
            onClick={() => onPrompt(hiddenRows)}
          />
        }
      >
        <p className="text-[15px] text-[var(--color-text-primary)]">{copy.verdict(hidden)}</p>
        <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
          {copy.scope(totals.pairs, depth, testsIncluded)}
        </p>
      </PageLede>
    );
  }
  // Some kept pairs predate the dependency check: "all clear" would claim more
  // than was checked.
  if (totals.unlabelled_pairs > 0) {
    return <p className="text-xs text-[var(--color-text-secondary)]">{copy.unchecked}</p>;
  }
  return (
    <CleanState
      align="start"
      title={copy.cleanTitle(depth)}
      description={copy.cleanBody(totals.pairs)}
    />
  );
}

/**
 * The area view's body: a verdict lede, then area pairs, hidden ones first. An
 * area pair is hidden only when no dependency joins the two areas at all;
 * layered areas that import each other are expected coupling, in a second
 * group. A ranked list rather than a matrix: on real indexes a few dozen of
 * a few hundred area pairs carry the finding, so a grid would be mostly empty.
 */
export function CouplingAreaPairList({
  data,
  copy,
  testsIncluded,
  onOpen,
  onPrompt,
  footer,
}: CouplingAreaPairListProps) {
  const pairs = data.area_pairs ?? [];
  const hiddenRows = pairs.filter((p) => p.hidden);
  const expected = pairs.filter((p) => !p.hidden);
  const linksAreas = (p: CouplingAreaPair) => Boolean(p.linked) && p.source !== p.target;
  const groups = [
    { rows: hiddenRows, heading: copy.hiddenMark },
    { rows: expected.filter(linksAreas), heading: copy.linkedMark },
    // One area with itself, pairs with nothing unexplained, or an index that predates the check.
    { rows: expected.filter((p) => !linksAreas(p)), heading: copy.otherMark },
  ].filter((g) => g.rows.length > 0);
  return (
    <div className="space-y-6">
      <Lede
        data={data}
        copy={copy}
        testsIncluded={testsIncluded}
        hiddenRows={hiddenRows}
        onPrompt={onPrompt}
      />

      {groups.map(({ rows, heading }) => (
        <section key={heading} aria-label={heading}>
          <h2 className="pb-2 text-[15px] font-medium text-[var(--color-text-primary)]">
            {heading}
          </h2>
          <ul className="border-t border-[var(--color-border-default)]">
            {rows.map((pair) => (
              <AreaPairRow
                key={`${pair.source}|${pair.target}`}
                pair={pair}
                copy={copy}
                onOpen={onOpen}
                onPrompt={onPrompt}
              />
            ))}
          </ul>
        </section>
      ))}

      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-[var(--color-text-secondary)]">
        <span>
          {data.totals.area_pairs > pairs.length
            ? copy.showing(pairs.length, data.totals.area_pairs)
            : null}
        </span>
        {footer}
      </div>
    </div>
  );
}
