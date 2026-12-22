import { getTranslations } from "next-intl/server";
import { PageSkeleton } from "@repowise-dev/ui/shared/loading-skeletons";
import { Skeleton } from "@repowise-dev/ui/ui/skeleton";

/**
 * Workspace overview, in the page's own order: the name and status line, the
 * four-figure ribbon, three Do next rows, then the repository rows. Hairlines,
 * not cards, so the page lands where the skeleton drew it.
 */
export default async function WorkspaceLoading() {
  const t = await getTranslations("loading");
  return (
    <PageSkeleton label={t("workspace")}>
      <div className="grid grid-cols-2 border-y border-[var(--color-border-default)] lg:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div
            key={i}
            className="space-y-2 border-[var(--color-border-default)] px-4 py-4 [&:not(:first-child)]:border-l"
          >
            <Skeleton className="h-3 w-24" />
            <Skeleton className="h-6 w-16" />
            <Skeleton className="h-3 w-32" />
          </div>
        ))}
      </div>
      <div className="space-y-3 border-t border-[var(--color-border-default)] pt-6 sm:pt-8">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="h-3 w-72 max-w-full" />
        {Array.from({ length: 3 }, (_, i) => (
          <Skeleton key={i} className="h-9 w-full" />
        ))}
      </div>
      <div className="space-y-3 border-t border-[var(--color-border-default)] pt-6 sm:pt-8">
        <Skeleton className="h-5 w-28" />
        {Array.from({ length: 3 }, (_, i) => (
          <Skeleton key={i} className="h-14 w-full" />
        ))}
      </div>
    </PageSkeleton>
  );
}
