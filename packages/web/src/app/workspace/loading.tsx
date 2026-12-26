import { getTranslations } from "next-intl/server";
import { PageSkeleton } from "@repowise-dev/ui/shared/loading-skeletons";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";

function Rows({ count, className }: { count: number; className: string }) {
  return (
    <div className="space-y-3">
      <Skeleton className="h-6 w-40" />
      {Array.from({ length: count }, (_, i) => (
        <Skeleton key={i} className={className} />
      ))}
    </div>
  );
}

/** The workspace overview, in the page's own order. */
export default async function WorkspaceLoading() {
  const t = await getTranslations("loading");
  return (
    <PageSkeleton label={t("workspace")}>
      <div className="grid gap-x-14 gap-y-9 lg:grid-cols-[1.45fr_1fr]">
        <Rows count={4} className="h-16 w-full" />
        <Rows count={3} className="h-16 w-full" />
      </div>
      <Rows count={3} className="h-12 w-full" />
    </PageSkeleton>
  );
}
