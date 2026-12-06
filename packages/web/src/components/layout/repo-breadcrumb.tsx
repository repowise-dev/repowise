"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { MessageSquare } from "lucide-react";
import { Breadcrumb } from "@repowise-dev/ui/shared/breadcrumb";
import type { BreadcrumbSegment } from "@repowise-dev/ui/shared/breadcrumb";
import { DocsModeBadge, type DocsMode } from "@repowise-dev/ui/docs/docs-mode-badge";
import {
  getRepoBreadcrumbDynamicLabel,
  getRepoBreadcrumbSegmentLabel,
  SEGMENT_MESSAGE_KEYS,
} from "./repo-breadcrumb-label";
import { showsRouteBreadcrumb } from "./repo-breadcrumb-route";
import { commitsViewHref } from "@/lib/changes";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";

export function RepoBreadcrumb({
  repoName,
  docsMode = "none",
}: {
  repoName: string;
  /** Provenance of the repo's wiki, from the repos API `docs_mode`. */
  docsMode?: DocsMode;
}) {
  const t = useTranslations("nav");
  const tb = useTranslations("breadcrumb");
  const ts = useTranslations("shell");
  const pathname = usePathname();
  const match = pathname.match(/^\/repos\/([^/]+)(.*)/);
  if (!match) {
    // The layout that renders this only wraps /repos/{id}. Reaching here means
    // the route moved out from under it and every page below lost its trail —
    // say so rather than rendering nothing.
    console.warn(`[breadcrumb] no repo in pathname, rendering no trail: ${pathname}`);
    return null;
  }

  const repoId = match[1];
  const rest = match[2]?.replace(/^\//, "").split("/").filter(Boolean) ?? [];

  const segments: BreadcrumbSegment[] = [
    { label: t("dashboard"), href: "/" },
    { label: repoName, href: `/repos/${repoId}` },
  ];

  let currentPath = `/repos/${repoId}`;
  let previous: string | undefined;
  for (const seg of rest) {
    currentPath += `/${seg}`;
    const messageKey = SEGMENT_MESSAGE_KEYS[seg];
    segments.push({
      // A configured segment is translated; a dynamic one is decoded —
      // except a decision's id, which is a hash and reads "Decision".
      label: messageKey
        ? tb(messageKey)
        : getRepoBreadcrumbDynamicLabel(seg, previous, tb),
      // `/changes` has no page of its own: the change list is a Commits view.
      href: currentPath === `/repos/${repoId}/changes` ? commitsViewHref(repoId, "changes") : currentPath,
    });
    previous = seg;
  }

  const showCrumbs = segments.length > 2 && showsRouteBreadcrumb(pathname);
  const showBadge = docsMode !== "none";
  // Nothing to show at the repo root with no docs — stay out of the way.
  // The Ask entry rides this row rather than earning one of its own: a bar
  // that exists only to hold a chat link is new permanent chrome.
  if (!showCrumbs && !showBadge) return null;
  const onChatPage = rest[0] === "chat";

  return (
    <div className="flex items-center justify-between gap-3 px-4 sm:px-6 py-2 border-b border-[var(--color-border-default)] bg-[var(--color-bg-surface)]">
      {showCrumbs ? <Breadcrumb segments={segments} LinkComponent={Link} /> : <span />}
      <div className="flex shrink-0 items-center gap-3">
        {showBadge && <DocsModeAction repoId={repoId} docsMode={docsMode} />}
        {!onChatPage && (
          <Link
            href={`/repos/${repoId}/chat`}
            className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-0.5 text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            <MessageSquare className="h-3.5 w-3.5" aria-hidden />
            {ts("ask")}
          </Link>
        )}
      </div>
    </div>
  );
}

/** The docs-mode chip as the way in to a model: it opens the model sheet,
 *  and a finished run refreshes the layout so the chip retires. */
function DocsModeAction({ repoId, docsMode }: { repoId: string; docsMode: DocsMode }) {
  const t = useTranslations("modelUpgrade");
  const router = useRouter();
  const upgrade = useModelUpgrade(repoId, { onGenerated: () => router.refresh() });
  return (
    <>
      <DocsModeBadge
        mode={docsMode}
        onAction={upgrade.openSheet}
        label={t("badgeLabel")}
        actionLabel={t("badgeAction")}
        title={t("badgeTitle")}
      />
      {upgrade.sheet}
    </>
  );
}
