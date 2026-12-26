import { getTranslations } from "next-intl/server";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { Skeleton, SkeletonRegion } from "@repowise-dev/ui/ui/skeleton";

/**
 * Skeleton in the Overview's reading order: identity header, the snapshot
 * (score beside its figures), the briefing, "Do next" with its time frames and
 * three rows, then the ask box. The current-change row has no
 * placeholder: most loads have none, and a reserved row would collapse.
 *
 * Shapes and widths track the real page deliberately: a skeleton that does not
 * match causes a visible reflow the moment content lands, which reads as
 * slower than showing nothing. (The owl stays reserved for brand moments.)
 */
export default async function OverviewLoading() {
  const t = await getTranslations("loading");
  return (
    <SkeletonRegion label={t("overview")}>
      <PageFrame>
        {/* Identity header: mark, name, meta row, sync */}
        {/* Stacks on a phone, as the header does: sync drops under the meta row. */}
        <div className="flex flex-col gap-4 sm:flex-row">
          <Skeleton className="hidden h-10 w-10 rounded-xl sm:block" />
          <div className="min-w-0 flex-1 space-y-2.5">
            <Skeleton className="h-7 w-48 max-w-full" />
            <Skeleton className="h-3 w-[32rem] max-w-full" />
          </div>
          <Skeleton className="h-8 w-20" />
        </div>

        {/* Snapshot: the score beside its figures */}
        <div className="grid grid-cols-1 gap-8 border-t border-[var(--color-border-default)] pt-7 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] lg:gap-12">
          <div className="space-y-2.5">
            <Skeleton className="h-3 w-24" />
            <Skeleton className="h-12 w-32" />
            <Skeleton className="h-3 w-16" />
            <Skeleton className="h-3 w-full max-w-[40ch]" />
          </div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-3">
            {Array.from({ length: 5 }).map((_, i) => (
              <div key={i} className="space-y-2 border-t border-[var(--color-border-default)] pt-3">
                <Skeleton className="h-2.5 w-20" />
                <Skeleton className="h-5 w-14" />
                <Skeleton className="h-3 w-full" />
              </div>
            ))}
          </div>
        </div>

        {/* Since you looked */}
        <div className="space-y-3">
          <Skeleton className="h-5 w-32" />
          <Skeleton className="h-16 w-full" />
        </div>

        {/* Do next: title, sentence, time frames, three rows */}
        <div className="space-y-3">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-3 w-80 max-w-full" />
          <Skeleton className="h-7 w-48" />
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-14 w-full" />
          ))}
        </div>

        {/* The ask box */}
        <Skeleton className="h-10 w-full" />
      </PageFrame>
    </SkeletonRegion>
  );
}
