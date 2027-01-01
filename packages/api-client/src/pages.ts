import { apiGet, apiPatch, apiPost } from "./client";
import type {
  PageResponse,
  PageSummary,
  PageVersionResponse,
  JobLaunchResponse,
  GenerateCascade,
} from "./types";

/**
 * How much of each page a listing should carry.
 *
 * `full` is every field and stays the default, so no existing caller changes
 * meaning. `summary` drops `content` and `metadata` — 95% of the bytes on a
 * large wiki, and read by nothing that renders a list — in exchange for a
 * `content_chars` count.
 */
export type PageFields = "full" | "summary";

interface ListPagesOpts {
  page_type?: string;
  sort_by?: string;
  order?: string;
  limit?: number;
  offset?: number;
}

export async function listPages(
  repoId: string,
  opts: ListPagesOpts & { fields: "summary" },
): Promise<PageSummary[]>;
export async function listPages(
  repoId: string,
  opts?: ListPagesOpts & { fields?: "full" },
): Promise<PageResponse[]>;
export async function listPages(
  repoId: string,
  opts?: ListPagesOpts & { fields?: PageFields },
): Promise<PageSummary[]> {
  return apiGet<PageSummary[]>("/api/pages", { repo_id: repoId, ...opts });
}

interface ListAllPagesOpts {
  page_type?: string;
  sort_by?: string;
  order?: string;
}

/** Fetch all pages for a repo, auto-paginating through the 500-item backend limit. */
export async function listAllPages(
  repoId: string,
  opts: ListAllPagesOpts & { fields: "summary" },
): Promise<PageSummary[]>;
export async function listAllPages(
  repoId: string,
  opts?: ListAllPagesOpts & { fields?: "full" },
): Promise<PageResponse[]>;
export async function listAllPages(
  repoId: string,
  opts?: ListAllPagesOpts & { fields?: PageFields },
): Promise<PageSummary[]> {
  // Batch size follows the shape, because the two differ by ~15x per row. 500
  // full rows is ~6 MB; 500 summary rows is ~0.4 MB, so the same number of
  // trips would be spent almost entirely on latency. Both stay under a couple
  // of megabytes per response.
  const fields = opts?.fields ?? "full";
  const PAGE_SIZE = fields === "summary" ? 2000 : 500;
  const all: PageSummary[] = [];
  let offset = 0;

  while (true) {
    // Kept sequential on purpose. Several concurrent multi-megabyte listings is
    // the request shape behind a past memory incident; the fix for a slow
    // listing is a smaller payload, not more of it at once.
    const batch = await listPages(repoId, {
      ...opts,
      limit: PAGE_SIZE,
      offset,
      fields,
    } as ListPagesOpts & { fields: "summary" });
    all.push(...batch);
    if (batch.length < PAGE_SIZE) break;
    offset += PAGE_SIZE;
  }

  return all;
}

/**
 * Page types whose row in a *list* is drawn from something a summary doesn't
 * carry: an onboarding slot lives in metadata. There are a couple of dozen such
 * pages against thousands of files, so they are fetched in full and merged in.
 *
 * The overview is here for the same reason it is worth having early anyway:
 * it is the page a reader opens on, and Present reads its guided tour.
 */
const TREE_HYDRATED_TYPES = [
  "repo_overview",
  "architecture_diagram",
  "onboarding",
] as const;

/**
 * Every page a docs tree draws, without the bodies: summary rows, with the few
 * page types a row needs in full merged in. A reader fetches the one page it
 * shows with {@link getPageById}.
 *
 * On a 10k-page wiki the full listing is ~76 MB over twenty-one sequential
 * round trips; this is ~9 MB over six.
 */
export async function listPageTree(
  repoId: string,
  pageType?: string,
): Promise<PageSummary[]> {
  const hydrating = pageType
    ? TREE_HYDRATED_TYPES.filter((t) => t === pageType)
    : TREE_HYDRATED_TYPES;

  const [summaries, ...hydrated] = await Promise.all([
    listAllPages(repoId, {
      ...(pageType ? { page_type: pageType } : {}),
      fields: "summary",
    }),
    ...hydrating.map((page_type) => listAllPages(repoId, { page_type })),
  ]);

  if (hydrated.length === 0) return summaries;
  const full = new Map<string, PageSummary>(hydrated.flat().map((p) => [p.id, p]));
  return summaries.map((p) => full.get(p.id) ?? p);
}

/**
 * Get page by its ID using the query-param endpoint (avoids path conflicts).
 *
 * Pass `repoId` whenever the caller knows it: a workspace server keeps a
 * separate store per repo and routes on that value, so without it the lookup
 * only ever reaches the default store. In one shared store, an id that several
 * repositories hold is a 409 without it.
 */
export async function getPageById(
  pageId: string,
  repoId?: string,
): Promise<PageResponse> {
  return apiGet<PageResponse>("/api/pages/lookup", {
    page_id: pageId,
    ...(repoId ? { repo_id: repoId } : {}),
  });
}

/** Get page versions by ID. `repoId` routes the lookup to the page's store in a
 *  workspace, and a repository-scoped credential is refused without it. */
export async function getPageVersions(
  pageId: string,
  repoId?: string,
  limit = 50,
): Promise<PageVersionResponse[]> {
  return apiGet<PageVersionResponse[]>("/api/pages/lookup/versions", {
    page_id: pageId,
    limit,
    ...(repoId ? { repo_id: repoId } : {}),
  });
}

/** Set or clear the human-curated note pinned above a page's generated content. */
export async function updatePageNotes(
  pageId: string,
  humanNotes: string | null,
  repoId: string,
): Promise<PageResponse> {
  const query = new URLSearchParams({ page_id: pageId, repo_id: repoId });
  return apiPatch<PageResponse>(
    `/api/pages/lookup/notes?${query}`,
    { human_notes: humanNotes },
  );
}

/**
 * Force-regenerate a single page by ID. Launches the job immediately and
 * returns its id + stream token (D1/D5).
 *
 * `cascade` controls the pages that summarize this one — `none` (default)
 * touches only this page, `dependents` also refreshes its module/layer/overview
 * containers, `full` refreshes repo-wide. Pass `style` for a per-page wiki-style
 * override; omit it to use the repo's style.
 *
 * `steering` is an instruction for this regeneration only, such as which part of
 * the code the page should focus on. It is appended to this page's prompt and
 * dropped afterwards; the page's stored notes are a separate field and this
 * never rewrites them. It rides in the request body, not the URL: up to 2000
 * characters percent-encodes past the proxy's request-line limit (431).
 */
export async function regeneratePage(
  pageId: string,
  opts?: { cascade?: GenerateCascade; style?: string; repoId?: string; steering?: string },
): Promise<JobLaunchResponse> {
  const steering = opts?.steering?.trim();
  return apiPost<JobLaunchResponse>(
    "/api/pages/lookup/regenerate",
    steering ? { steering } : undefined,
    undefined,
    {
      page_id: pageId,
      ...(opts?.repoId ? { repo_id: opts.repoId } : {}),
      ...(opts?.cascade ? { cascade: opts.cascade } : {}),
      ...(opts?.style ? { style: opts.style } : {}),
    },
  );
}
