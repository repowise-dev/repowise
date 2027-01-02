"use client";

import { useCallback, useSyncExternalStore } from "react";
import { useTranslations } from "next-intl";
import { useMetaVersion } from "@/lib/hooks/use-meta-version";
import { activeNewRoutes, navOwnsRoute, subscribeNewSurfaces } from "@/lib/release-moment";
import type { NavItem } from "./nav-items";

/** Whether a nav entry leads to a page the latest upgrade highlighted. */
export function useIsNewNavItem(): (item: Pick<NavItem, "href" | "exact">) => boolean {
  const version = useMetaVersion().meta?.server_version ?? null;
  // A string, so an unchanged list keeps its identity between renders.
  const snapshot = () => activeNewRoutes(version).join("\n");
  const routes = useSyncExternalStore(subscribeNewSurfaces, snapshot, () => "");
  return useCallback(
    (item) => !!routes && routes.split("\n").some((r) => navOwnsRoute(r, item.href, item.exact)),
    [routes],
  );
}

/** "New" after a nav label. */
export function NewMark() {
  const t = useTranslations("shell");
  return (
    <span className="ml-auto shrink-0 text-[10px] font-medium text-[var(--color-accent-primary)]">
      <span className="sr-only">, </span>
      {t("newMark")}
    </span>
  );
}
