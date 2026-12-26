"use client";

/** "Where it reaches": one sentence, the map, what the map leaves out, and the files of the module picked on it. */

import { useMemo, useRef, useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";
import { splitPath } from "../lib/path-parts";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../ui/select";
import { Skeleton, SkeletonRegion } from "../ui/skeleton";
import type { Reach } from "./blast-map-model";
import { ModuleFiles, reachedWords } from "./module-files";
import { MAP_DOT, ModuleMap, nodeIn } from "./module-map";
import { DOTS_MAX } from "./module-map-layout";
import { buildModuleMap, COLUMN_FOLD, viewOf, type MapView, type ModuleMap as Modules } from "./module-map-model";
import { moduleOf } from "./module-names";
import { ACTION, BODY, DIM, FOCUS, H2, INK, NameBreaks, SECTION, type Href } from "./review-parts";
import { count } from "./review-status";
import type { WholeReach } from "./use-reach";

const DEPTHS = [1, 2, 3, 4, 5];

/** How far the page looks, said as a sentence whose number can be changed. */
function DepthLine({ value, reading, onChange }: { value: number; reading: number | null; onChange: (depth: number) => void }) {
  return (
    <p className="flex flex-wrap items-center gap-x-1">
      <span id="review-depth">Looks up to</span>
      <Select value={String(value)} onValueChange={(v) => onChange(Number(v))}>
        <SelectTrigger
          aria-labelledby="review-depth"
          className={cn(
            "h-auto w-auto gap-1 border-0 bg-transparent px-0 py-0 text-xs text-[var(--color-text-secondary)] shadow-none hover:text-[var(--color-text-primary)] max-sm:min-h-10",
            FOCUS,
          )}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {DEPTHS.map((d) => (
            <SelectItem key={d} value={String(d)} className="text-xs">
              {count(d, "import")}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <span>away.</span>
      {reading !== null && <span>Reading up to {count(reading, "import")}...</span>}
    </p>
  );
}

function Legend() {
  const dot = (color: string, words: string) => (
    <span className="inline-flex items-center gap-1.5">
      <span className="h-[7px] w-[7px] rounded-full" style={{ background: color }} aria-hidden />
      {words}
    </span>
  );
  return (
    <div className={cn("flex flex-wrap gap-x-4 gap-y-1 text-xs", DIM)}>
      {dot(MAP_DOT.changed, "Changed file")}
      {dot(MAP_DOT.reached, "Reached file")}
      {dot(MAP_DOT.poor, "Poor health")}
      <span className="inline-flex items-center gap-1.5 max-md:hidden">
        <span className="h-1.5 w-4 bg-[var(--color-node-neutral)]" aria-hidden />
        Thicker: more files that way
      </span>
    </div>
  );
}

/** What the reach comes to, in one sentence: the file most shortest paths go through when there is one. */
function Lead({ reach, map }: { reach: Reach; map: Modules | null }) {
  // Shares are of every reached file, so one is named only once all of them are read.
  if (map?.gate && reach.modules !== null) {
    const { path, files } = map.gate;
    return (
      <>
        The index's shortest path to {formatNumber(files)} of the {formatNumber(reach.files.length)} files goes through{" "}
        <span className={cn("font-mono text-xs", INK)} title={path}>
          <NameBreaks text={splitPath(path).name} />
        </span>{" "}
        in {reach.labels.get(moduleOf(path))}.
      </>
    );
  }
  const where = reach.modules === null ? "" : ` in ${count(reach.modules, "module")}`;
  return (
    <>
      {count(reach.filesTotal, "file")}
      {where} {reach.filesTotal === 1 ? "depends" : "depend"} on this change.
    </>
  );
}

function newFilesNote(reach: Reach): string | null {
  const n = reach.changed.filter((c) => c.notIndexed).length;
  if (n === 0) return null;
  return `${count(n, "changed file")} ${n === 1 ? "is" : "are"} newer than the index, so what ${n === 1 ? "it reaches" : "they reach"} is not known.`;
}

/** What the map does not show, so its counts never read as everything there is. */
function notDrawn(reach: Reach, map: Modules): string | null {
  const parts: string[] = [];
  if (reach.testsTotal > 0) parts.push(`${count(reach.testsTotal, "test file")} that ${reach.testsTotal === 1 ? "imports" : "import"} the change`);
  const tests = reach.changed.filter((c) => c.isTest).length;
  if (tests > 0) parts.push(count(tests, "changed test file"));
  // A file newer than the index may well be imported: that is said on its own line.
  const idle = map.idle.map((m) => ({ label: m.label, files: m.changed.filter((c) => !c.notIndexed).length })).filter((m) => m.files > 0);
  if (idle.length > 0) {
    const files = idle.reduce((n, m) => n + m.files, 0);
    parts.push(`${count(files, "changed file")} that ${files === 1 ? "adds" : "add"} no other file to the map, in ${idle.map((m) => m.label).join(", ")}`);
  }
  return parts.length > 0 ? `Not drawn: ${parts.join(", ")}.` : null;
}

/** How the lines are to be read, when some of them wait for a module to be pointed at. */
function linesNote(view: MapView): string | null {
  if (view.busiestOnly) return "One line per module, the busiest way into it. Point at or pick a module to see all its links.";
  if (view.links.length > view.drawn.length) return "Links between modules at the same distance show when you point at or pick one of them.";
  return null;
}

/**
 * Why there is no map: no file outside the change imports it, only tests do, or
 * the index has not read it yet. Changed files that import each other are not
 * in the answer, so it speaks of unchanged files only.
 */
function noReachWords(reach: Reach): string {
  const source = reach.changed.filter((c) => !c.isTest);
  if (source.length > 0 && source.every((c) => c.notIndexed))
    return "Every changed file is newer than the index, so what the change reaches is not known yet.";
  if (reach.testsTotal > 0)
    return `Outside the change, only ${count(reach.testsTotal, "test file")} ${reach.testsTotal === 1 ? "imports" : "import"} the changed files, so there is no map to draw.`;
  return "No unchanged file in the index imports the changed files, so there is no map to draw.";
}

function Section({ lead, legend, children }: { lead: ReactNode; legend?: boolean; children?: ReactNode }) {
  return (
    <section aria-labelledby="review-reach" className={SECTION}>
      <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-2">
        <div className="min-w-0 flex-[1_1_480px] max-sm:basis-full">
          <h2 id="review-reach" className={H2}>
            Where it reaches
          </h2>
          <p className={cn("mt-1", BODY)}>{lead}</p>
        </div>
        {legend && <Legend />}
      </div>
      {children}
    </section>
  );
}

const NOTES = cn("mt-5 space-y-0.5 text-xs leading-[1.6]", DIM);

function MapReading() {
  return (
    <SkeletonRegion className="mt-6 space-y-3" label="Reading the map..." showLabel>
      <div className="grid grid-cols-3 gap-x-16 gap-y-8 max-md:grid-cols-1">
        {Array.from({ length: 6 }).map((_, i) => (
          <Skeleton key={i} className="h-12 w-full" />
        ))}
      </div>
    </SkeletonRegion>
  );
}

/** How much of the reach is read, and the way to read on: shown even while no source file is among it. */
function ReadMore({ data: { partial, error, reach } }: { data: WholeReach }) {
  if (!partial) return null;
  return (
    <p>
      {reach.files.length === 0 ? "No source file is among" : "Drawn from"} the nearest {formatNumber(partial.read)} of {formatNumber(partial.total)} files.{" "}
      {partial.more && (
        <button type="button" className={ACTION} onClick={partial.more} disabled={partial.loading}>
          {partial.loading ? "Reading more..." : "Read more files"}
        </button>
      )}
      {error && <span role="alert"> {error}</span>}
    </p>
  );
}

/** The drawn map with its notes and the picked module's files. */
function DrawnMap({
  data,
  modules,
  fileHref,
  depth,
}: {
  data: WholeReach;
  modules: Modules;
  fileHref: Href;
  depth: ReactNode;
}) {
  const { reach } = data;
  const [opened, setOpened] = useState<ReadonlySet<number>>(() => new Set());
  const [chosen, setChosen] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const view = useMemo(() => viewOf(modules, opened), [modules, opened]);
  const module = modules.modules.find((m) => m.id === chosen);
  const close = () => {
    if (chosen !== null) nodeIn(box.current, chosen)?.focus();
    setChosen(null);
  };
  const lines = linesNote(view);
  const left = notDrawn(reach, modules);
  const bridged = modules.throughTests.size;
  const fresh = newFilesNote(reach);
  const crowded = view.nodes.some((n) => Math.max(n.changed.length, n.reached.length) > DOTS_MAX);
  return (
    <div ref={box}>
      <ModuleMap
        view={view}
        chosen={module ? module.id : null}
        onChoose={setChosen}
        onOpenColumn={(distance) => setOpened((now) => new Set(now).add(distance))}
        linesNote={lines && <p className={cn("mt-5 text-xs leading-[1.6]", DIM)}>{lines}</p>}
      />
      <div className={cn(NOTES, "[p+&]:mt-0.5")}>
        {left && <p>{left}</p>}
        {bridged > 0 && <p>The shortest path to {count(bridged, "file")} goes straight through a test file, so no line shows it.</p>}
        {fresh && <p>{fresh}</p>}
        {crowded && <p>At most {formatNumber(DOTS_MAX)} dots are drawn for one module. The counts are whole.</p>}
        <ReadMore data={data} />
        {depth}
        {opened.size > 0 && view.nodes.length > COLUMN_FOLD && (
          <p>
            <button
              type="button"
              className={ACTION}
              onClick={() => {
                setOpened(new Set());
                setChosen(null);
              }}
            >
              Show fewer modules
            </button>
          </p>
        )}
      </div>
      <p role="status" className="sr-only">
        {module ? `${module.label}. ${reachedWords(modules, module)} Files listed under the map.` : ""}
      </p>
      {module && <ModuleFiles key={module.id} map={modules} module={module} fileHref={fileHref} onClose={close} />}
    </div>
  );
}

export function ReachSection({
  data,
  fileHref,
  depth: shownDepth,
  readingDepth,
  onDepth,
}: {
  data: WholeReach;
  fileHref: Href;
  /** How far the reach on screen looks. */
  depth: number;
  /** The depth picked and still being read, if any. */
  readingDepth: number | null;
  onDepth: (depth: number) => void;
}) {
  const { reach } = data;
  const modules = useMemo(() => (data.map === "ready" ? buildModuleMap(reach) : null), [data.map, reach]);
  const depth = <DepthLine value={shownDepth} reading={readingDepth} onChange={onDepth} />;
  if (reach.filesTotal === 0) {
    const all = noReachWords(reach);
    const fresh = all.startsWith("Every") ? null : newFilesNote(reach);
    return (
      <Section lead={all}>
        <div className={NOTES}>
          {fresh && <p>{fresh}</p>}
          <ReadMore data={data} />
          {depth}
        </div>
      </Section>
    );
  }
  return (
    <Section lead={<Lead reach={reach} map={modules} />} legend={modules !== null}>
      {modules ? (
        <DrawnMap data={data} modules={modules} fileHref={fileHref} depth={depth} />
      ) : data.map === "failed" ? (
        <p role="alert" className={cn("mt-5 text-xs", DIM)}>
          {data.error}{" "}
          <button type="button" className={ACTION} onClick={data.retry}>
            Try again
          </button>
        </p>
      ) : (
        <MapReading />
      )}
    </Section>
  );
}
