"use client";

/**
 * Generated wiki body for a file page's Documentation tab, linked against the
 * repo's page list.
 *
 * Client-side because `WikiMarkdown` needs a `buildHref` function prop to link
 * inline path refs, and a function cannot cross from the server route into a
 * client component. Routing through `pageHref` sends file pages to their file
 * route and directory refs to their module page in the docs reader (the file
 * route returns 404 for a directory).
 */

import { useCallback } from "react";
import Link from "next/link";
import { WikiMarkdown } from "@repowise-dev/ui/wiki/wiki-markdown";
import { usePages } from "@/lib/hooks/use-pages";
import { pageHref } from "@/lib/utils/page-href";

export function FileDocMarkdown({
  repoId,
  content,
}: {
  repoId: string;
  content: string;
}) {
  const { pages } = usePages(repoId);
  const buildHref = useCallback(
    (pageId: string) => pageHref(repoId, pageId),
    [repoId],
  );

  return (
    <WikiMarkdown
      content={content}
      pages={pages}
      buildHref={buildHref}
      LinkComponent={Link}
    />
  );
}
