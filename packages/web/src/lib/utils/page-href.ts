import { docsPagePath, fileEntityPath, filePageId } from "@repowise-dev/ui/shared/entity";

/** The `file_page:` id prefix, derived from the builder rather than restated,
 *  so the parse here cannot drift from the construction there. */
const FILE_PAGE_PREFIX = filePageId("");

/** A heading section of a Markdown or extracted document. Its id is
 *  `document_section:<path>#<slug>`; the slug never holds a `#`. */
const DOCUMENT_SECTION_PREFIX = "document_section:";

/** Whether a wiki page id names one section of a document. */
export function isDocumentSectionId(pageId: string): boolean {
  return pageId.startsWith(DOCUMENT_SECTION_PREFIX);
}

/** Where a repo's LLM provider and model are set up. */
export function providerSetupHref(repoId: string): string {
  return `/repos/${repoId}/settings/models`;
}

/**
 * Resolve the best in-app destination for a wiki page id.
 *
 * File pages route to the canonical file entity page. A document section opens
 * its document's file page at the section's heading: a repository Markdown file
 * renders there with heading ids, and `HeadingHashScroll` finds the one the
 * slug names. Everything else opens
 * inside the docs SPA (`/docs?page=`) instead of the standalone wiki route, so
 * navigation keeps the tree/reading context.
 */
export function pageHref(repoId: string, pageId: string): string {
  const prefix = `/repos/${repoId}`;
  if (pageId.startsWith(FILE_PAGE_PREFIX)) {
    return fileEntityPath(prefix, pageId.slice(FILE_PAGE_PREFIX.length));
  }
  if (isDocumentSectionId(pageId)) {
    const ref = pageId.slice(DOCUMENT_SECTION_PREFIX.length);
    const hash = ref.lastIndexOf("#");
    if (hash > 0) {
      const slug = ref.slice(hash + 1);
      const file = fileEntityPath(prefix, ref.slice(0, hash));
      return slug ? `${file}#${encodeURIComponent(slug)}` : file;
    }
  }
  return docsPagePath(prefix, pageId);
}
