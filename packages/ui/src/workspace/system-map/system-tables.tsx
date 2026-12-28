"use client";

/**
 * The page's tables: every part, which is also the text form of the drawing,
 * and the systems when there are too many parts to draw. On a phone each row
 * stacks its cells and names them.
 */

import { useMemo, useState, type ReactNode } from "react";
import { cn } from "../../lib/cn";
import { formatNumber } from "../../lib/format";
import { TABLE_HEAD } from "../../shared/table-styles";
import { placeWords, providesWords } from "./link-words";
import type { SystemPageCopy } from "./page-copy";
import { TEXT_LINK } from "./map-styles";
import { countRepos, isOutside, nameList, type SystemGroup, type SystemPart, type SystemView } from "./system-view";

/** Rows a table lists before "Show all". */
const TABLE_ROWS = 25;
/** Names a cell lists before "and N more". */
const CELL_NAMES = 3;

const TITLE = "text-lg font-semibold text-[var(--color-text-primary)]";

interface Row {
  id: string;
  name: string;
  detail: string;
  on: boolean;
  onOpen: () => void;
  cells: ReactNode[];
}

interface FactTableProps {
  title: string;
  /** The first names the row; `end` marks figure columns. */
  columns: { label: string; end?: boolean }[];
  rows: Row[];
  /** Rows at the end that say nothing but a name: they start folded. */
  bare?: number;
  copy: SystemPageCopy;
}

function FactTable({ title, columns, rows, bare = 0, copy }: FactTableProps) {
  const [all, setAll] = useState(false);
  const told = rows.length - bare;
  const few = Math.min(TABLE_ROWS, told || rows.length);
  const shown = all ? rows : rows.filter((r, i) => i < few || r.on);
  const first = columns[0]!;
  // A column with nothing in any row is left out.
  const rest = columns.slice(1).flatMap((c, at) => (rows.some((r) => r.cells[at]) ? [{ ...c, at }] : []));
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <h2 className={TITLE}>{title}</h2>
      <table className="block w-full border-collapse text-left text-xs text-[var(--color-text-primary)] sm:table">
        <thead className="sr-only sm:not-sr-only sm:table-header-group">
          <tr className={cn(TABLE_HEAD, "border-b border-[var(--color-border-default)]")}>
            {[first, ...rest].map((c) => (
              <th key={c.label} scope="col" className={cn("py-2 pr-4 font-normal", c.end && "text-right")}>
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="block sm:table-row-group">
          {shown.map((row) => (
            <tr key={row.id} className={cn("block border-b border-[var(--color-border-default)] py-2.5 sm:table-row sm:py-0", row.on && "bg-[var(--color-bg-elevated)]")}>
              <th scope="row" className="block font-normal sm:table-cell sm:py-2 sm:pr-4 sm:align-top" aria-label={`${first.label}: ${row.name}`}>
                <button
                  type="button"
                  onClick={row.onOpen}
                  className="cursor-pointer text-left text-[15px] font-semibold leading-snug [overflow-wrap:anywhere] hover:underline hover:underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                >
                  {row.name}
                </button>
                {row.detail && <span className="block text-[var(--color-text-secondary)]">{row.detail}</span>}
              </th>
              {rest.map((c) => (
                <td key={c.label} className={cn("block sm:table-cell sm:py-2.5 sm:pr-4 sm:align-top", c.end && "tabular-nums sm:text-right", !row.cells[c.at] && "hidden")}>
                  <span className="text-[var(--color-text-secondary)] sm:hidden">{c.label}: </span>
                  {row.cells[c.at]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > few && (
        <button type="button" onClick={() => setAll(!all)} className={cn(TEXT_LINK, "self-start text-xs font-medium")}>
          {all ? copy.showFewer : few === told ? copy.showUnlinked(bare) : copy.showAll(rows.length)}
        </button>
      )}
    </section>
  );
}

export interface PartsTableProps {
  title: string;
  parts: readonly SystemPart[];
  view: SystemView;
  selected: string | null;
  onShow: (part: string) => void;
  copy: SystemPageCopy;
}

/** Every part, most used first; those with no link are folded at the end. Outside systems are named by the parts that call them. */
export function PartsTable({ title, parts, view, selected, onShow, copy }: PartsTableProps) {
  const near = useMemo(() => partNeighbours(view), [view]);
  const linked = useMemo(() => new Set([...view.links, ...view.others].flatMap((l) => [l.user, l.provider])), [view]);
  const rows = useMemo(
    () =>
      parts
        .filter((part) => !isOutside(part) || part.id === selected)
        .map((part) => ({ part, near: near.get(part.id) }))
        .sort((a, b) => Number(linked.has(b.part.id)) - Number(linked.has(a.part.id)) || used(b.near) - used(a.near) || total(b.near) - total(a.near)),
    [parts, near, linked, selected],
  );
  const repos = useMemo(() => countRepos(view.parts), [view]);
  const names = (ids: Set<string> | undefined) => (ids?.size ? nameList([...ids], view, copy, CELL_NAMES) : null);
  return (
    <FactTable
      title={title}
      copy={copy}
      bare={rows.filter((r) => !linked.has(r.part.id)).length}
      columns={[copy.colPart, copy.colCalledBy, copy.colCalls, copy.colData].map((label) => ({ label }))}
      rows={rows.map(({ part, near: n }) => ({
        id: part.id,
        name: part.label,
        detail: [copy.kind(part.kind), placeWords(part, part.label === part.name ? repos : 1, copy), part.run?.noDeployFile ? copy.noDeployFile : providesWords(part, copy)].filter(Boolean).join(", "),
        on: part.id === selected,
        onOpen: () => onShow(part.id),
        cells: [names(n?.calledBy), names(n?.calls), names(n?.data)],
      }))}
    />
  );
}

interface PartNeighbours {
  calledBy: Set<string>;
  calls: Set<string>;
  data: Set<string>;
  usedBy: Set<string>;
}

const used = (n: PartNeighbours | undefined) => n?.usedBy.size ?? 0;
const total = (n: PartNeighbours | undefined) => (n ? n.calls.size + n.data.size : 0);

/** Every part's neighbours in one pass, for the table's cells and order. */
function partNeighbours(view: SystemView): Map<string, PartNeighbours> {
  const out = new Map<string, PartNeighbours>();
  const at = (id: string) => {
    let row = out.get(id);
    if (!row) out.set(id, (row = { calledBy: new Set(), calls: new Set(), data: new Set(), usedBy: new Set() }));
    return row;
  };
  for (const link of view.links) {
    at(link.provider).usedBy.add(link.user);
    const { from, to } = link;
    (link.role === "calls" ? at(from).calls : at(from).data).add(to);
    (link.role === "calls" ? at(to).calledBy : at(to).data).add(from);
  }
  return out;
}

export interface SystemsTableProps {
  systems: readonly SystemGroup[];
  onOpen: (system: SystemGroup) => void;
  copy: SystemPageCopy;
}

/** Systems, most used first, with how many other systems they touch. */
export function SystemsTable({ systems, onOpen, copy }: SystemsTableProps) {
  return (
    <FactTable
      title={copy.systems}
      copy={copy}
      columns={[{ label: copy.colSystem }, ...[copy.colParts, copy.colUsedBySystems, copy.colUsesSystems].map((label) => ({ label, end: true }))]}
      rows={systems.map((s) => ({
        id: s.id,
        name: s.label,
        detail: "",
        on: false,
        onOpen: () => onOpen(s),
        cells: [s.parts.length, s.usedBy.size, s.uses.size].map(formatNumber),
      }))}
    />
  );
}
