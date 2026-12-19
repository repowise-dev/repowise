import { docsPagePath, fileEntityPath, filePageId } from "@repowise-dev/ui/shared/entity";

/** The `file_page:` id prefix, derived from the builder rather than restated,
 *  so the parse here cannot drift from the construction there. */
const FILE_PAGE_PREFIX = filePageId("");

/**
 * Resolve the best in-app destination for a wiki page id.
 *
 * File pages route to the canonical file entity page; everything else opens
 * inside the docs SPA (`/docs?page=`) instead of the standalone wiki route,
 * so navigation keeps the tree/reading context.
 */
/** Where a repo's LLM provider and model are set up. */
export function providerSetupHref(repoId: string): string {
  return `/repos/${repoId}/settings/models`;
}

export function pageHref(repoId: string, pageId: string): string {
  const prefix = `/repos/${repoId}`;
  if (pageId.startsWith(FILE_PAGE_PREFIX)) {
    return fileEntityPath(prefix, pageId.slice(FILE_PAGE_PREFIX.length));
  }
  return docsPagePath(prefix, pageId);
}

/**
 * The configured Next.js `basePath` prefix (for example `/preview`), derived
 * from the browser URL: `usePathname()` leaves the prefix out, while
 * `window.location.pathname` keeps it. Code that writes a URL by hand
 * (`history.replaceState`, `window.location.href`) must put the prefix back,
 * or it navigates outside the dashboard. Returns "" when there is no prefix
 * or the two pathnames do not line up, so callers keep today's behaviour.
 */
export function basePathPrefix(
  pathname: string | null,
  browserPathname: string,
): string {
  if (!pathname || !browserPathname.endsWith(pathname)) return "";
  return browserPathname.slice(0, browserPathname.length - pathname.length);
}
