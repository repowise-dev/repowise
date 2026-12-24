/** The entry files the box counts, each a link: its walkthrough, else its file page. */

import { BookOpen } from "lucide-react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { fileEntityPath } from "@repowise-dev/ui/shared/entity";
import type { ZoomNode } from "@repowise-dev/ui/zoom";
import { pageHref } from "@/lib/utils/page-href";

export function ZoomEntryFiles({ node, repoId }: { node: ZoomNode; repoId: string }) {
  const t = useTranslations("zoom.detail");
  const files = node.entry_files ?? [];
  const rest = node.metrics.entry_point_count - files.length;
  if (files.length === 0) return null;
  // The box is named by its folder already, so a path reads from there.
  const inside = node.path ? `${node.path}/` : "";
  return (
    <ul className="m-0 list-none space-y-1 p-0 pb-2">
      {files.map(({ path, walkthrough_page_id: page }) => (
        <li key={path} className="min-w-0">
          <Link
            href={page ? pageHref(repoId, page) : fileEntityPath(`/repos/${repoId}`, path)}
            title={page ? t("openWalkthrough", { path }) : path}
            aria-label={page ? t("openWalkthrough", { path }) : undefined}
            className="block break-all font-mono text-[11px] text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            {path.startsWith(inside) ? path.slice(inside.length) : path}
            {page && <BookOpen aria-hidden className="ml-1 inline h-3 w-3" />}
          </Link>
        </li>
      ))}
      {rest > 0 && (
        <li className="text-[11px] text-[var(--color-text-tertiary)]">{t("moreEntryPoints", { count: rest })}</li>
      )}
    </ul>
  );
}
