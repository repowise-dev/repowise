/**
 * The facts a change review reads from one blast-radius result. Pure: the
 * same result always reads the same way. The map is built from these in
 * `module-map-model.ts`.
 *
 * Tests are counted apart: a test that imports the changed code is a test to
 * run, never code the change reaches. Counting them as reach made a one-file
 * change read as "2,295 files reached", 2,095 of them tests.
 */

import type { AffectedSignal, BlastRadiusResponse, ChangeBlastRadiusResponse } from "@repowise-dev/types/blast-radius";
import { HEALTH_BAND_LABEL, formatScore, isWeakHealthBand, bandForScore } from "@repowise-dev/types/health";

type Result = BlastRadiusResponse & { affected_signals?: AffectedSignal[] } & Partial<
    Pick<ChangeBlastRadiusResponse, "transitive_total" | "reach_summary">
  >;

/** What the index knows about a file. `null` is unknown, never "fine". */
export interface FileMarks {
  path: string;
  healthScore: number | null;
  isHotspot: boolean | null;
  /** Listed by the analysis as having no test evidence at all. */
  untested: boolean;
  /** The file is itself a test (only ever set for changed files; reach keeps tests apart). */
  isTest?: boolean;
  /** New since the last index run: no graph, health or owner yet, so none is claimed. */
  notIndexed?: boolean;
}

/** A file the change reaches: how many imports away, through which file, in which module. */
export interface ReachedFile extends FileMarks {
  depth: number;
  via: string | null;
  module: string;
}

/** One analysis read once: changed files, the source files it reaches, the tests apart. */
export interface Reach {
  changed: FileMarks[];
  /** Source files that import the change, nearest first. Tests excluded. */
  files: ReachedFile[];
  /** Test files that import the change at any depth: run them, never count them as reach. */
  tests: string[];
  /** Every source file reached; more than `files.length` when the server sent one page of them. */
  filesTotal: number;
  /** Every test file reached; more than `tests.length` when the server sent one page. */
  testsTotal: number;
  direct: number;
  /** Modules reached, by the rule the map draws them; null while only part of the files is read. */
  modules: number | null;
  maxHop: number;
  /** Changed files something imports directly. */
  imported: Set<string>;
}

/** Whether a server sent one page of the reached files rather than all of them. */
export function isPartial(result: Result): boolean {
  return result.transitive_total != null && result.transitive_total > result.transitive_affected.length;
}

/**
 * Whether the reached files carry the edge the map is drawn from. An older
 * server always sends it; a paging one only when asked (`with_graph`).
 */
export function hasEdges(result: Result): boolean {
  return result.transitive_total == null || result.transitive_affected.some((t) => t.via != null);
}

/** The next page of a change's reached files added to what is already read. */
export function appendPage<R extends Result & { next_offset?: number | null }>(result: R, page: R): R {
  const seen = new Set((result.affected_signals ?? []).map((s) => s.path));
  return {
    ...result,
    transitive_affected: [...result.transitive_affected, ...page.transitive_affected],
    affected_signals: [...(result.affected_signals ?? []), ...(page.affected_signals ?? []).filter((s) => !seen.has(s.path))],
    test_gaps: [...new Set([...result.test_gaps, ...page.test_gaps])],
    next_offset: page.next_offset ?? null,
  };
}

const CONTAINERS = new Set(["packages", "apps", "libs", "services", "crates", "modules", "plugins"]);

/**
 * A file's module, the one rule this page uses: its package, then the first
 * folder under the package's source root.
 * `packages/server/src/repowise/server/mcp_server/x.py` is
 * `server/mcp_server`; a file at the package's root is `server (top)`.
 *
 * A path heuristic, deliberately: it reads the common monorepo and `src/`
 * layouts with no index field.
 */
export function moduleOf(path: string): string {
  const dirs = path.split("/").slice(0, -1);
  if (dirs.length === 0) return "(root)";
  const inContainer = CONTAINERS.has(dirs[0]!) && dirs.length > 1;
  const pkg = dirs[inContainer ? 1 : 0]!;
  let rest = dirs.slice(inContainer ? 2 : 1);
  if (rest[0] === "src" || rest[0] === "lib") rest = rest.slice(1);
  // A namespace or import root that repeats the package's name (`repowise/server`,
  // `server`) is the package itself, not a folder in it.
  const own = rest.slice(0, 3).indexOf(pkg);
  if (own >= 0) rest = rest.slice(own + 1);
  return rest.length > 0 ? `${pkg}/${rest[0]}` : `${pkg} (top)`;
}

const TEST_PATH = /(^|\/)(tests?|__tests__|specs?)\/|(^|\/)test_[^/]+\.py$|_test\.(py|go|rb)$|\.(test|spec)\.[cm]?[jt]sx?$/;

/**
 * Whether a path is a test. The index decides for a file it has read, so
 * product code named `test_impact.py` counts as code and the counts here match
 * the server's. The name decides for a file it has not read yet, and on an
 * older server that sends no flag.
 */
export function isTestFile(path: string, signal: AffectedSignal | undefined): boolean {
  if (signal?.is_test) return true;
  if (signal?.is_test === false && signal.indexed !== false) return false;
  return TEST_PATH.test(path);
}

export function isWeak(m: FileMarks): boolean {
  return m.healthScore !== null && isWeakHealthBand(bandForScore(m.healthScore));
}

/** How much a file asks for attention: changed often, weak health, no tests. */
export function attention(m: FileMarks): number {
  return (m.isHotspot ? 1 : 0) + (isWeak(m) ? 1 : 0) + (m.untested ? 1 : 0);
}

/** Every mark a file carries, in words, for tooltips and the review prompt. */
export function describeMarks(m: FileMarks): string[] {
  const words: string[] = [];
  if (m.healthScore !== null)
    words.push(`${HEALTH_BAND_LABEL[bandForScore(m.healthScore)]} health ${formatScore(m.healthScore)}`);
  else words.push("Health not scored");
  if (m.isHotspot) words.push("Changed often");
  if (m.untested) words.push("No test found");
  if (m.notIndexed) words.push("New since the last index: health, owners and importers not known yet");
  return words;
}

function byAttentionThenPath(a: FileMarks, b: FileMarks): number {
  return attention(b) - attention(a) || a.path.localeCompare(b.path);
}

const PACKAGE_INIT = /(^|\/)__init__\.py$/;

function marksReader(result: Result): (path: string) => FileMarks {
  const signals = new Map((result.affected_signals ?? []).map((s) => [s.path, s]));
  const gaps = new Set(result.test_gaps);
  // Without signals (an older server, a manual file pick there) the changed
  // files still carry the analysis's own hotspot verdict.
  const hotspotFallback = new Map(result.direct_risks.map((d) => [d.path, d.is_hotspot]));
  return (path) => {
    const s = signals.get(path);
    return {
      path,
      healthScore: s?.health_score ?? null,
      isHotspot: s ? s.is_hotspot : (hotspotFallback.get(path) ?? null),
      // A test is what tests the code, and a package's `__init__.py` is
      // tested through the modules it gathers: neither needs a test of its own.
      // A file the index does not have yet has no test evidence either way.
      untested: gaps.has(path) && !isTestFile(path, s) && !PACKAGE_INIT.test(path) && s?.indexed !== false,
      isTest: isTestFile(path, s),
      notIndexed: s?.indexed === false,
    };
  };
}

/** Read one result into the facts every part of the review shows. */
export function readReach(result: Result, changedFiles: string[]): Reach {
  const signals = new Map((result.affected_signals ?? []).map((s) => [s.path, s]));
  const marks = marksReader(result);
  const files: ReachedFile[] = [];
  const tests: string[] = [];
  for (const t of result.transitive_affected) {
    const signal = signals.get(t.path);
    if (isTestFile(t.path, signal)) tests.push(t.path);
    // "No test" is said of changed files only: whether a dependent is tested is
    // not about this change, and the direct-import rule behind it undercounts.
    else
      files.push({ ...marks(t.path), untested: false, depth: t.depth, via: t.via ?? null, module: moduleOf(t.path) });
  }
  const loaded = {
    changed: changedFiles.map(marks).sort(byAttentionThenPath),
    files,
    tests,
    filesTotal: files.length,
    testsTotal: tests.length,
    direct: files.filter((f) => f.depth === 1).length,
    modules: new Set(files.map((f) => f.module)).size,
    maxHop: files.reduce((m, f) => Math.max(m, f.depth), 0),
    imported: new Set(files.filter((f) => f.depth === 1 && f.via).map((f) => f.via!)),
  };
  const all = result.reach_summary;
  if (!all) return loaded;
  // The server names them from every row's `via`, which a page without the map leaves out.
  const imported = new Set(all.imported);
  if (!isPartial(result)) return { ...loaded, imported };
  // One page of a wide change: the counts are the server's, over every reached file.
  return {
    ...loaded,
    filesTotal: all.files,
    testsTotal: all.tests,
    direct: all.direct,
    modules: null,
    maxHop: all.max_depth,
    imported,
  };
}

/**
 * Files to look at first: changed or one import away, and marked as changed
 * often, weak health or untested. Changed files lead; then the most marks.
 */
export function riskySpots(reach: Reach, limit = 5): (FileMarks & { changed: boolean })[] {
  return [
    ...reach.changed.map((m) => ({ ...m, changed: true })),
    ...reach.files.filter((f) => f.depth === 1).map((f) => ({ ...f, changed: false })),
  ]
    .filter((n) => attention(n) > 0)
    .sort((a, b) => Number(b.changed) - Number(a.changed) || attention(b) - attention(a) || a.path.localeCompare(b.path))
    .slice(0, limit);
}
