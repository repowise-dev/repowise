"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { Breadcrumb } from "@repowise-dev/ui/shared/breadcrumb";
import { ROUTE_BAR } from "@/components/layout/repo-breadcrumb-route";
import { GLOBAL_SETTINGS_BASE, asSettingsGroup, settingsHref } from "./settings-groups";

/**
 * "Settings > <tab>" over the global settings pages, in the same strip as a
 * repository's trail, so a global page says where it is the way a repo page does.
 */
export function SettingsBreadcrumb() {
  const t = useTranslations("nav");
  const tg = useTranslations("settings.groups");
  const pathname = usePathname() ?? "";
  const tab = pathname.startsWith(`${GLOBAL_SETTINGS_BASE}/`) ? asSettingsGroup(pathname.split("/")[2]) : null;
  if (!tab) return null;
  return (
    <div className={ROUTE_BAR}>
      <Breadcrumb
        segments={[
          { label: t("settings"), href: GLOBAL_SETTINGS_BASE },
          { label: tg(`${tab}.title`), href: settingsHref(tab) },
        ]}
        LinkComponent={Link}
      />
    </div>
  );
}
