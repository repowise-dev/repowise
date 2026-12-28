"use client";

import { splitPath } from "../lib/path-parts";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { isWeak, type FileMarks, type ReachedFile } from "./blast-map-model";
import { waysInto, type MapModule, type ModuleMap } from "./module-map-model";
import { ACTION, DIM, HealthText, NameBreaks, PathRef, SMALL, useShowAll, type Href } from "./review-parts";
import { count } from "./review-status";

const FIRST = 12;
const WAYS = 4;

type Row = FileMarks & Partial<Pick<ReachedFile, "depth" | "via">>;

/** Nearest first, then poor health, then the lowest score; the changed files lead. */
function rowsOf(module: MapModule): Row[] {
  const score = (m: Row) => m.healthScore ?? 11;
  const reached = [...module.reached].sort(
    (a, b) => a.depth - b.depth || Number(isWeak(b)) - Number(isWeak(a)) || score(a) - score(b) || a.path.localeCompare(b.path),
  );
  return [...module.changed, ...reached];
}

/** "On the index's shortest paths: 9 files through server/mcp_server, 3 files through other files in this module." */
export function reachedWords(map: ModuleMap, module: MapModule): string {
  if (module.reached.length === 0) return "Changed here. No other file in it is reached.";
  const { ways, inside, tests } = waysInto(map, module);
  const label = (id: string) => map.modules.find((m) => m.id === id)?.label ?? id;
  const parts = ways.slice(0, WAYS).map((w) => `${count(w.files, "file")} through ${label(w.id)}`);
  if (ways.length > WAYS) parts.push(`more through ${count(ways.length - WAYS, "other module")}`);
  if (inside > 0) parts.push(`${count(inside, "file")} through other files in this module`);
  if (tests > 0) parts.push(`${count(tests, "file")} through test files`);
  if (parts.length === 0) return `Reached: ${count(module.reached.length, "file")}.`;
  return `On the index's shortest paths: ${parts.join(", ")}.`;
}

const CELL = "py-[7px] pr-4 align-top max-sm:inline max-sm:py-0 max-sm:pr-2";

/** The files of the module picked on the map, under it. */
export function ModuleFiles({
  map,
  module,
  fileHref,
  onClose,
}: {
  map: ModuleMap;
  module: MapModule;
  fileHref: Href;
  onClose: () => void;
}) {
  const { all, showAll, list } = useShowAll<HTMLTableSectionElement>(FIRST);
  const rows = rowsOf(module);
  const shown = all ? rows : rows.slice(0, FIRST);
  return (
    <div className="mt-6 border-t border-[var(--color-border-hover)] pt-[18px]">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2">
        <h3 className="text-lg font-medium text-[var(--color-accent-secondary)] [overflow-wrap:anywhere]">
          <NameBreaks text={module.label} />
        </h3>
        <button type="button" className={ACTION} onClick={onClose}>
          Close
        </button>
      </div>
      <p className={SMALL}>
        {reachedWords(map, module)}
      </p>
      <table className="mt-3 w-full border-collapse text-xs leading-normal text-[var(--color-text-secondary)] max-sm:block">
        <thead className="max-sm:sr-only">
          <tr className={cn("text-left", DIM)}>
            {["File", "Health", "Distance", "Shortest path through"].map((h) => (
              <th key={h} scope="col" className="pb-1.5 pr-4 pt-1 font-normal">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody ref={list} className="max-sm:block">
          {shown.map((f) => (
            <tr key={f.path} className="border-t border-[var(--color-border-default)] max-sm:block max-sm:py-2">
              <td className={cn(CELL, "w-[44%] max-sm:block max-sm:w-auto")}>
                <PathRef path={f.path} href={fileHref?.(f.path)} />
              </td>
              <td className={cn(CELL, "whitespace-nowrap")}>
                <HealthText m={f} />
              </td>
              <td className={cn(CELL, "whitespace-nowrap", DIM)}>{f.depth ? count(f.depth, "step") : "Changed"}</td>
              <td className={cn(CELL, "font-mono [overflow-wrap:anywhere]", DIM)}>
                {f.via && (
                  <span title={f.via}>
                    <span className="sm:hidden">through </span>
                    <NameBreaks text={splitPath(f.via).name} />
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > shown.length && (
        <button type="button" className={cn(ACTION, "mt-3")} onClick={showAll}>
          Show all {formatNumber(rows.length)}
        </button>
      )}
    </div>
  );
}
