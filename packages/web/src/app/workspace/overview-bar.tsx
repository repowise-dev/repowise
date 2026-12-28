"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import { Breadcrumb } from "@repowise-dev/ui/shared/breadcrumb";
import { ROUTE_BAR } from "@/components/layout/repo-breadcrumb-route";

/** "Dashboard > Workspace overview", in the strip a repository's trail sits in. No Ask: chat reads one repository. */
export function OverviewBar() {
  const t = useTranslations("nav");
  return (
    <div className={ROUTE_BAR}>
      <Breadcrumb
        segments={[{ label: t("dashboard"), href: "/" }, { label: t("workspaceOverview") }]}
        LinkComponent={Link}
      />
    </div>
  );
}
