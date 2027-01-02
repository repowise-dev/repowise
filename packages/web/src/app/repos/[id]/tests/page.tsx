import type { Metadata } from "next";
import { getTranslations } from "next-intl/server";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { ReleaseNotice } from "@/components/layout/release-notice";
import { TestsView } from "@/components/tests/tests-view";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

export const metadata: Metadata = { title: "Tests" };

/**
 * `/repos/[id]/tests`: test coverage, measured from an ingested report or
 * inferred from the graph. Named for tests rather than coverage because
 * `/docs/coverage` already means documentation freshness.
 */
export default async function TestsPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const t = await getTranslations("views.tests");
  const tc = await getTranslations("common");
  return (
    <PageShell icon={<VIEW_ICONS.tests />} title={t("title")} description={t("description")}>
      <ReleaseNotice
        id="tests-weak-files"
        version="0.66.0"
        title={t("releaseNoticeTitle")}
        dismissLabel={tc("dismiss")}
      >
        {t("releaseNoticeLine")}
      </ReleaseNotice>
      <TestsView repoId={id} />
    </PageShell>
  );
}
