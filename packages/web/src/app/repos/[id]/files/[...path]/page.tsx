import type { Metadata } from "next";
import { notFound } from "next/navigation";
import Link from "next/link";
import { bundledLanguages, getSingletonHighlighter, type BundledLanguage } from "shiki";
import { getFileContent, getFileDetail } from "@/lib/api/files";
import { ApiClientError } from "@/lib/api/client";
import { WikiMarkdown } from "@repowise-dev/ui/wiki/wiki-markdown";
import {
  docsPagePath,
  fileEntityPath,
  symbolEntityPath,
} from "@repowise-dev/ui/shared/entity";
import {
  asFilePageTab,
  asLineNumber,
  buildFilePanels,
  fileTabsFor,
  isMarkdownPath,
  FilePageHeader,
  resolveFileTab,
  type FilePageTab,
} from "@repowise-dev/ui/files";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { FilePageHost } from "@/components/files/file-page-host";
import { HeadingHashScroll } from "@/components/files/heading-hash-scroll";
import { FileTestsPanel } from "@/components/files/file-tests-panel";
import { FileHealthPanel } from "@/components/files/file-health-panel";
import { FileDocReferencesPanel } from "@/components/files/file-doc-references-panel";
import { FileWikiMarkdown } from "./file-wiki-markdown";
import type { FileDetailResponse } from "@repowise-dev/types/files";

/** Matches the sibling routes (`decisions`, the repo root, the four workspace
 *  pages). Reading `searchParams` below keeps the route itself dynamic, so
 *  what this buys is the segment's default fetch cache: `apiGet` sets no
 *  `cache`/`next` options, so the aggregate and the file content are otherwise
 *  re-fetched on every render. Their inputs only move when the index is
 *  rebuilt. */
export const revalidate = 30;

interface Props {
  params: Promise<{ id: string; path: string[] }>;
  searchParams: Promise<{ tab?: string; line?: string | string[] }>;
}

/**
 * The three tabs whose bodies read one of the four unbounded blocks the
 * aggregate can drop (`fields=slim`): the wiki body, the covered-line array,
 * per-function blame and per-finding `details`. Landing on any other tab does
 * not need them, and the four together are most of the payload.
 */
const HEAVY_TABS: readonly FilePageTab[] = ["doc", "health", "coverage"];

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { path } = await params;
  const filePath = path.map(decodeURIComponent).join("/");
  return { title: filePath.split("/").pop() ?? filePath };
}

/** Line-decorated shiki output is held in memory for the whole request and
 *  then crosses the client boundary as a string, so the ceiling is on the
 *  rendered page rather than on the source. 100KB is ~2.5k lines of code —
 *  past that the coverage tab falls back to the summary-only view. */
const MAX_HIGHLIGHTED_BYTES = 100_000;

const THEMES = { light: "github-light", dark: "vesper" } as const;

/** Best-effort shiki render of the file with per-line coverage attributes.
 *  Returns undefined when the source can't be fetched or highlighted —
 *  the Coverage tab falls back to the summary-only view. A `?line=N` link on
 *  a file no test ran still gets the source, untinted, to carry the mark. */
async function renderCoverageCode(
  content: string | undefined,
  detail: FileDetailResponse,
  line: number | undefined,
): Promise<string | undefined> {
  if (!content || !detail.coverage) return undefined;
  // Line numbers measured on another version of the file would tint the
  // wrong lines; the tab says why the source is untinted instead.
  if (detail.coverage.freshness === "stale") return undefined;
  if (detail.coverage.covered_lines.length === 0) {
    return renderLinkedSource(content, detail, line);
  }
  return highlightSource(content, detail, new Set(detail.coverage.covered_lines));
}

/** The source for a `?line=N` deep link, untinted. Undefined when the line is
 *  past the end of the file, so an out-of-range link reads as no link. */
async function renderLinkedSource(
  content: string | undefined,
  detail: FileDetailResponse,
  line: number | undefined,
): Promise<string | undefined> {
  if (!content || line === undefined) return undefined;
  // A trailing newline ends the last line rather than opening another one.
  if (line > content.replace(/\n$/, "").split("\n").length) return undefined;
  // Past the highlight cap the link still lands: plain text, one numbered
  // line per row, so the mark has a line to find.
  if (content.length > MAX_HIGHLIGHTED_BYTES) return plainSource(content);
  return highlightSource(content, detail);
}

const ESCAPES: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;" };

/** The source as escaped plain text, with `data-line` on every line. */
function plainSource(content: string): string {
  const rows = content
    .replace(/\n$/, "")
    .split("\n")
    .map((text, i) => {
      const safe = text.replace(/[&<>]/g, (c) => ESCAPES[c] ?? c);
      return `<span class="line" data-line="${i + 1}">${safe}</span>`;
    });
  return `<pre><code>${rows.join("\n")}</code></pre>`;
}

/** Shiki HTML with `data-line` on every line and, when `covered` is given,
 *  `data-covered` on the lines it holds. Undefined past the size cap or when
 *  highlighting fails. */
async function highlightSource(
  content: string,
  detail: FileDetailResponse,
  covered?: Set<number>,
): Promise<string | undefined> {
  if (content.length > MAX_HIGHLIGHTED_BYTES) return undefined;

  // Resolve the grammar before highlighting rather than catching a throw and
  // running a second full pass in "text". An unknown language is a known
  // state, not an exception.
  const declared = detail.graph?.language?.toLowerCase();
  const lang =
    declared && declared in bundledLanguages ? (declared as BundledLanguage) : "text";

  try {
    // Singleton: one highlighter and one grammar/theme registry for the
    // process, loaded on demand. The `codeToHtml` shortcut used to build a
    // fresh one per call off the full bundle — every language, both themes.
    const highlighter = await getSingletonHighlighter({
      themes: [THEMES.light, THEMES.dark],
      langs: [],
    });
    if (lang !== "text" && !highlighter.getLoadedLanguages().includes(lang)) {
      await highlighter.loadLanguage(lang);
    }
    return highlighter.codeToHtml(content, {
      lang,
      themes: THEMES,
      defaultColor: false,
      transformers: [
        {
          line(node, line) {
            if (covered?.has(line)) node.properties["data-covered"] = "y";
            // Real file lines, so a selection here can name a real range.
            node.properties["data-line"] = String(line);
          },
        },
      ],
    });
  } catch {
    return undefined;
  }
}

/** Whether the full aggregate would give the Health tab something to show. */
function healthTabHasBody({
  health,
  function_blame,
  function_blame_count,
}: FileDetailResponse): boolean {
  if (!health) return false;
  // The count rather than the array: slim drops the rows, so an empty array and
  // a dropped one are the same shape on the wire.
  const blame = function_blame_count ?? function_blame.length;
  return health.metric !== null || health.findings.length > 0 || blame > 0;
}

export default async function FileEntityPage({ params, searchParams }: Props) {
  const { id, path } = await params;
  const { tab, line } = await searchParams;
  const filePath = path.map(decodeURIComponent).join("/");
  const prefix = `/repos/${id}`;

  const requested = asFilePageTab(tab);
  // Only a landing on one of the heavy tabs pays for the heavy blocks. The
  // aggregate's `fields=slim` skips the blame query outright and empties the
  // other three, and the host round-trips on the first click into a tab this
  // render could not produce a body for.
  const wantsFull = requested !== undefined && HEAVY_TABS.includes(requested);
  const highlightLine = asLineNumber(line);

  // The traverser reports `markdown` for PDF and Office files too, so the
  // suffix decides, never `graph.language`.
  const markdownPath = isMarkdownPath(filePath);

  let detail: FileDetailResponse;
  let source: string | undefined;
  try {
    // Only the Coverage tab, a `?line=N` link and a Markdown file's
    // Documentation use the source, and reading the file off disk costs three
    // DB queries of its own inside `/file-content`. Fetched beside the
    // aggregate rather than after it: the highlight needs `detail`, but the
    // source bytes do not.
    [detail, source] = await Promise.all([
      getFileDetail(id, filePath, { fields: wantsFull ? "full" : "slim" }),
      requested === "coverage" || highlightLine !== undefined || markdownPath
        ? getFileContent(id, filePath).catch(() => undefined)
        : Promise.resolve(undefined),
    ]);
  } catch (err) {
    if (err instanceof ApiClientError && err.status === 404) notFound();
    throw err;
  }

  // Slim keeps the wiki reference but omits its body, so a generated page
  // still wins over the file's own text.
  const markdown = markdownPath && !detail.wiki_page;

  const tabs = fileTabsFor(detail);
  const initialTab =
    markdown && source !== undefined && tab === undefined && highlightLine === undefined
      ? "doc"
      : resolveFileTab(requested, tabs);

  // A line link always gives Overview the source, whichever tab it opens on:
  // the host switches tabs client-side and keeps `line` in the URL, so a later
  // click back to Overview must still find the marked line. On Coverage the
  // tab's own source carries the mark too.
  const [coverageCodeHtml, sourceCodeHtml] = await Promise.all([
    requested === "coverage" ? renderCoverageCode(source, detail, highlightLine) : undefined,
    highlightLine !== undefined ? renderLinkedSource(source, detail, highlightLine) : undefined,
  ]);

  // Which tabs this render could not produce a usable body for. A tab with
  // nothing behind it is left out: clicking Documentation on a file that has
  // no page would otherwise buy a round trip to be shown the same empty state.
  const refetchTabs: FilePageTab[] = [];
  if (!wantsFull) {
    if (detail.wiki_page) refetchTabs.push("doc");
    if (healthTabHasBody(detail)) refetchTabs.push("health");
  }
  const covered = detail.coverage;
  const highlightPossible =
    !!covered &&
    covered.freshness !== "stale" &&
    (covered.covered_line_count ?? covered.covered_lines.length) > 0;
  // Gated on not already being here. Land on `?tab=coverage` for a file over
  // the highlight size cap and `coverageCodeHtml` is undefined for good — so
  // without this, every click on the tab you are already on re-ran the whole
  // aggregate to produce byte-identical output, which is the Phase 1 bug.
  if (highlightPossible && !coverageCodeHtml && requested !== "coverage") {
    refetchTabs.push("coverage");
  }

  // Only when a page actually exists. The docs reader answers a `?page=` it
  // cannot find by naming the page that is missing, which is the right reply
  // to a reader who typed it and the wrong one to a link this page offered:
  // we already know here whether there is anything to open.
  const wikiHref = detail.wiki_page
    ? docsPagePath(prefix, detail.wiki_page.id)
    : undefined;

  // A failed read says so rather than claiming the file has no page. A reload
  // reads the file again.
  const docSlot = markdown ? (
    source !== undefined ? (
      <WikiMarkdown content={source} repositoryFile />
    ) : (
      <p role="alert" className="text-sm text-[var(--color-error)]">
        Could not load this Markdown file. Reload the page to try again.
      </p>
    )
  ) : detail.wiki_page?.content ? (
    <FileWikiMarkdown repoId={id} content={detail.wiki_page.content} />
  ) : undefined;
  const panels = buildFilePanels({
    data: detail,
    linkPrefix: prefix,
    fileHref: (p) => fileEntityPath(prefix, p),
    symbolHref: (s) => symbolEntityPath(prefix, s),
    ...(docSlot ? { docSlot } : {}),
    coverageCodeHtml,
    sourceCodeHtml,
    highlightLine,
    healthPanel: detail.health ? (
      <FileHealthPanel
        repoId={id}
        filePath={detail.file_path}
        health={detail.health}
        functionBlame={detail.function_blame}
      />
    ) : undefined,
    testsPanel: <FileTestsPanel repoId={id} filePath={detail.file_path} />,
    docReferencesPanel: (
      <FileDocReferencesPanel repoId={id} filePath={detail.file_path} />
    ),
    LinkComponent: Link,
  });

  return (
    <PageFrame>
      <FilePageHost
        // Keyed on the path so a soft navigation between two file pages
        // remounts the shell. Without it React preserves the tab state at the
        // same tree position and the active tab strands out of sync with the
        // URL the new page was rendered for.
        key={detail.file_path}
        header={
          <FilePageHeader
            data={detail}
            linkPrefix={prefix}
            wikiHref={wikiHref}
            LinkComponent={Link}
          />
        }
        tabs={tabs}
        panels={panels}
        repositoryMarkdown={markdown}
        initialTab={initialTab}
        refetchTabs={refetchTabs}
      />
      {/* A search hit on a document section links to `file#slug`. Keyed like
          the host, so moving to another file's section mounts it again. */}
      {markdown && source !== undefined && <HeadingHashScroll key={detail.file_path} />}
    </PageFrame>
  );
}
