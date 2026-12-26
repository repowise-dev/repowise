"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { MessageSquare } from "lucide-react";
import { Breadcrumb } from "@repowise-dev/ui/shared/breadcrumb";
import type { BreadcrumbSegment } from "@repowise-dev/ui/shared/breadcrumb";
import { DocsModeBadge, type DocsMode } from "@repowise-dev/ui/docs/docs-mode-badge";
import {
  getRepoBreadcrumbSegmentLabel,
  getRepoBreadcrumbSegmentMessageKey,
  isRepoBreadcrumbPage,
} from "./repo-breadcrumb-label";
import { ROUTE_BAR, showsRouteBreadcrumb } from "./repo-breadcrumb-route";
import { commitsViewHref } from "@/lib/changes";
import { asSettingsGroup } from "@/components/settings/settings-groups";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";

type Translate = (key: string) => string;

/**
 * What one segment reads as. A settings tab reads as its tab title (General,
 * Coverage), never its slug; a configured segment, or a decision id, is
 * translated; anything else (another dynamic id, a path we do not know)
 * keeps its decoded value.
 */
function segmentLabel(rest: readonly string[], index: number, tb: Translate, tg: Translate): string {
  const tab = rest[0] === "settings" && index === 1 ? asSettingsGroup(rest[1]) : null;
  if (tab) return tg(`${tab}.title`);
  const messageKey = getRepoBreadcrumbSegmentMessageKey(rest, index);
  return messageKey ? tb(messageKey) : getRepoBreadcrumbSegmentLabel(rest[index] ?? "");
}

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
  const tg = useTranslations("settings.groups");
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
  for (const [index, seg] of rest.entries()) {
    currentPath += `/${seg}`;
    segments.push({
      label: segmentLabel(rest, index, tb, tg),
      // `/changes` has no page of its own: the change list is a Commits view.
      ...(currentPath === `/repos/${repoId}/changes`
        ? { href: commitsViewHref(repoId, "changes") }
        : isRepoBreadcrumbPage(rest, index)
          ? { href: currentPath }
          : {}),
    });
  }

  const showCrumbs = segments.length > 2 && showsRouteBreadcrumb(pathname);
  const showBadge = docsMode !== "none";
  // Nothing to show at the repo root with no docs — stay out of the way.
  // The Ask entry rides this row rather than earning one of its own: a bar
  // that exists only to hold a chat link is new permanent chrome.
  if (!showCrumbs && !showBadge) return null;
  const onChatPage = rest[0] === "chat";

  return (
    <div className={`flex items-center justify-between gap-3 ${ROUTE_BAR}`}>
      {showCrumbs ? <Breadcrumb segments={segments} LinkComponent={Link} expandLabel={tb("expand")} /> : <span />}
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
