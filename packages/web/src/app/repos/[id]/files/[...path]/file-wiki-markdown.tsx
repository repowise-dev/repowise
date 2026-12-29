"use client";

import Link from "next/link";
import { WikiMarkdown } from "@repowise-dev/ui/wiki/wiki-markdown";
import { usePages } from "@/lib/hooks/use-pages";
import { pageHref } from "@/lib/utils/page-href";

export function FileWikiMarkdown({
  repoId,
  content,
}: {
  repoId: string;
  content: string;
}) {
  const { pages } = usePages(repoId);
  return (
    <WikiMarkdown
      content={content}
      pages={pages}
      buildHref={(pageId) => pageHref(repoId, pageId)}
      LinkComponent={Link}
    />
  );
}
