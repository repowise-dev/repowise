import { getTranslations } from "next-intl/server";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { SkeletonRegion, Skeleton } from "@repowise-dev/ui/ui/skeleton";

/** Mirrors the page: the docs header band, the figure beside its sentence, the page list. */
export default async function DocsCoverageLoading() {
  const t = await getTranslations("loading");
  return (
    <SkeletonRegion className="flex h-full flex-col" label={t("coverage")}>
      <div className="shrink-0 border-b border-[var(--color-border-default)] px-4 py-3 sm:px-6">
        <Skeleton className="h-6 w-56 max-w-full" />
      </div>
      <PageFrame maxWidth="wide" className="flex-1">
        <div className="flex flex-col gap-5 lg:flex-row lg:gap-12">
          <Skeleton className="h-20 w-full max-w-[220px]" />
          <Skeleton className="h-20 w-full max-w-[62ch]" />
        </div>
        <Skeleton className="h-72 w-full" />
      </PageFrame>
    </SkeletonRegion>
  );
}
