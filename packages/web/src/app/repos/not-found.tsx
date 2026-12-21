import Link from "next/link";
import { LayoutDashboard } from "lucide-react";
import { getTranslations } from "next-intl/server";
import { RouteNotFound } from "@repowise-dev/ui/shared/route-states";

/** A repository the API does not know: removed, or a stale link. */
export default async function RepoGone() {
  const t = await getTranslations("errors");

  return (
    <RouteNotFound
      title={t("repoGoneTitle")}
      description={t("repoGoneBody")}
      linksLabel={t("notFoundLinks")}
      links={[
        <Link key="dashboard" href="/">
          <LayoutDashboard aria-hidden />
          {t("dashboard")}
        </Link>,
      ]}
    />
  );
}
