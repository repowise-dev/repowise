import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import { getStatsHighlights } from "@/lib/api/stats";
import { ApiClientError } from "@/lib/api/client";
import { PageShell } from "@repowise-dev/ui/shared";
import { StatsView } from "@/components/stats/stats-view";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("views.stats");
  return { title: t("title") };
}

interface Props {
  params: Promise<{ id: string }>;
}

export default async function StatsPage({ params }: Props) {
  const { id } = await params;
  const t = await getTranslations("views.stats");

  let data;
  try {
    data = await getStatsHighlights(id);
  } catch (err) {
    if (err instanceof ApiClientError && err.status === 404) notFound();
    throw err;
  }

  return (
    <PageShell
      title={t("title")}
      icon={<VIEW_ICONS.stats />}
      description={t("description")}
      maxWidth="wide"
    >
      <StatsView data={data} repoId={id} />
    </PageShell>
  );
}
