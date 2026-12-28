import type { Metadata } from "next";
import { getTranslations } from "next-intl/server";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { PerformanceTab } from "@/components/code-health/performance-tab";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

export const metadata: Metadata = { title: "Production" };

/**
 * `/repos/[id]/production`: what the code does when it runs. Production
 * errors, slow routes and statements, stored profiles, and the ranked causes
 * they confirm. Every filter, the open cause (`?opportunity=`) and its drawers
 * ride in the URL, so the links Code Health's old Performance tab minted
 * redirect here and open the same view.
 */
export default async function ProductionPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const t = await getTranslations("views.production");
  return (
    <PageShell icon={<VIEW_ICONS.production />} title={t("title")} description={t("description")}>
      <PerformanceTab repoId={id} />
    </PageShell>
  );
}
