import type { Metadata } from "next";
import { getTranslations } from "next-intl/server";
import { PageShell } from "@repowise-dev/ui/shared/page-shell";
import { FilesExplorer } from "@/components/files/files-explorer";
import { VIEW_ICONS } from "@repowise-dev/ui/view-icons";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("views.files");
  return { title: t("title") };
}

export default async function FilesIndexPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const t = await getTranslations("views.files");

  return (
    <PageShell
      maxWidth="wide"
      icon={<VIEW_ICONS.files />}
      title={t("title")}
      description={t("description")}
    >
      <FilesExplorer repoId={id} />
    </PageShell>
  );
}
