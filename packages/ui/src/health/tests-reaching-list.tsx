"use client";

import useSWR from "swr";
import type { ReachedVia, TestsReachingFile } from "@repowise-dev/types/health";

import { FoldedList } from "../shared/folded-list";
import { PathText } from "../shared/path-text";
import { Skeleton } from "../ui/skeleton";

export interface TestsReachingListProps {
  filePath: string;
  /**
   * Fetches the answer for one file. Optional so a host that has not wired the
   * endpoint renders nothing rather than an error.
   */
  fetcher?: (filePath: string) => Promise<TestsReachingFile>;
  /** Namespaces the SWR key so two repos never share a cached answer. */
  cacheKey: string;
  /** Opens a test file. Omitted where there is nowhere to go. */
  onSelect?: (path: string) => void;
  /**
   * Renders the heading and the framing sentence. The file page wants them; the
   * drill-down under the chart already sits beneath a heading that says it.
   */
  heading?: boolean;
}

/**
 * The tests that reach one file, per the dependency graph.
 *
 * This is a *relationship*, and it is stated as one: "6 tests run this file",
 * naming them. It is deliberately never a score with a bar beside it. Reaching
 * has no line attribution behind it, so a number on a scale would be a coverage
 * figure the data cannot support, and the moment it becomes one we have rebuilt
 * the confusion the core spent its whole design avoiding.
 *
 * `via` is carried through rather than flattened because the tiers are
 * different claims. A test whose calls run into the file is strong evidence; a
 * test that merely imports it, directly or through another module, is real
 * but much cruder, and a reader deciding whether this file
 * is guarded needs to know which one they have.
 */
export function TestsReachingList({
  filePath,
  fetcher,
  cacheKey,
  onSelect,
  heading = true,
}: TestsReachingListProps) {
  const { data, error, isLoading } = useSWR<TestsReachingFile>(
    fetcher ? `tests-reaching:${cacheKey}:${filePath}` : null,
    () => fetcher!(filePath),
    { revalidateOnFocus: false },
  );

  if (!fetcher) return null;
  if (isLoading) return <Skeleton className="h-16 w-full max-w-[52ch] rounded-md" />;

  // A failed request and a walk the server could not finish read the same: the
  // answer is unknown, which must not render as "no test reaches this".
  if (error || data?.basis === "unavailable") {
    return (
      <div className="flex flex-col gap-1.5">
        {heading ? <Heading>Tests reaching this file</Heading> : null}
        <p className="max-w-[62ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          Could not load which tests reach this file. Try again in a moment.
        </p>
      </div>
    );
  }

  if (data?.cannot_tell) {
    return (
      <div className="flex flex-col gap-1.5">
        {heading ? <Heading>Tests reaching this file</Heading> : null}
        <p className="max-w-[62ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          The graph cannot tell. No test calls into this file or imports it, but a
          longer chain of imports leads here from one, so it may be tested. A
          coverage report answers it.
        </p>
      </div>
    );
  }

  // A file no test reaches is the honest answer, not an error, and it is the
  // one the reader most needs: it is the whole left column of the chart.
  if (!data || !data.reached || data.tests.length === 0) {
    return (
      <div className="flex flex-col gap-1.5">
        {heading ? <Heading>Tests reaching this file</Heading> : null}
        <p className="max-w-[62ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
          No test reaches this file through the graph: none calls into it,
          imports it or is named for it.
          That is a floor, not a verdict. Code a framework invokes, such as a
          route handler, a CLI command or a plugin registry, and names looked up
          at run time are invisible to it.
        </p>
      </div>
    );
  }

  // The walk's count, not the length of what survived the cap. A file reached by
  // 124 tests ships 50 of them, and printing that 50 as the answer would be a
  // silent truncation of exactly the kind this tab exists to avoid.
  const count = data.total ?? data.tests.length;

  return (
    <div className="flex flex-col gap-2">
      {heading ? <Heading>Tests reaching this file</Heading> : null}
      <p className="max-w-[62ch] text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        <strong className="font-semibold text-[var(--color-text-primary)]">
          {count} {count === 1 ? "test file" : "test files"}
        </strong>{" "}
        {viaSentence(data.via, count === 1)}
      </p>
      <FoldedList total={count}>
        {data.tests.map((t) => (
          <li key={t}>
            {onSelect ? (
              <button
                type="button"
                onClick={() => onSelect(t)}
                className="group w-full py-2 text-left"
              >
                <PathText path={t} />
              </button>
            ) : (
              <span className="block py-2">
                <PathText path={t} />
              </span>
            )}
          </li>
        ))}
      </FoldedList>
      <p className="text-xs text-[var(--color-text-tertiary)]">
        Found by: {TIER_LABEL[data.via ?? "call-graph"]}. No coverage report needed.
      </p>
    </div>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return (
    <h3 className="text-[13px] font-semibold text-[var(--color-text-primary)]">
      {children}
    </h3>
  );
}

const TIER_LABEL: Record<ReachedVia, string> = {
  "call-graph": "call graph",
  "import-graph": "import graph",
  "indirect-import": "indirect import",
  "name-match": "file name",
  "mocked-only": "only tests that replace it",
};

/**
 * Names the claim rather than the tier. "Reached via call-graph" is our word for
 * it; "runs into this file" is what it means to the person reading.
 */
function viaSentence(via: ReachedVia | null, one: boolean): string {
  if (via === "import-graph") {
    return one
      ? "imports this file. Nothing calls into it, so the test loads it without necessarily running any of it."
      : "import this file. Nothing calls into it, so they load it without necessarily running any of it.";
  }
  if (via === "mocked-only") {
    return one
      ? "reaches this file only to replace it with a double, so it never runs the code."
      : "reach this file only to replace it with a double, so none of them runs its code.";
  }
  if (via === "name-match") {
    return "named for this file. The graph finds no call or direct import from there to here.";
  }
  if (via === "indirect-import") {
    return one
      ? "imports a file that imports this one: a test helper or a package entry file. It neither imports nor calls this file directly, so it loads it without necessarily running any of it."
      : "import a file that imports this one: a test helper or a package entry file. None imports or calls it directly, so they load it without necessarily running any of it.";
  }
  return one
    ? "runs into this file: its calls reach code defined here, within three hops."
    : "run into this file: their calls reach code defined here, within three hops.";
}
